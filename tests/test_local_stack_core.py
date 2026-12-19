"""CPU-only contract tests: no real model, proxy, WSL, GPU or external calls."""
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from local_stack.gateway import prepare_chat
from local_stack.registry import StackError, load_registry, normalize_context, validate_model
from local_stack.runtime import ModelRuntime, server_arguments


def fixture_model(root, model_id="saluki27b"):
    model = root / (model_id + ".gguf")
    model.write_bytes(b"GGUFfixture")
    engine = root / "llama-server.exe"
    engine.touch()
    return {"id": model_id, "name": model_id, "path": str(model), "engine": str(engine), "context": 8192, "context_presets": [4096, 8192], "max_output_tokens": 2048, "input": ["text"], "kv_cache": "q4_0", "batch_size": 128, "ubatch_size": 64, "gpu_layers": 99, "extra_args": [], "context_verified": True}


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.raw = fixture_model(self.root)
        self.registry = self.root / "config" / "models.json"
        self.registry.parent.mkdir()
        self.registry.write_text(json.dumps({"schema_version": 1, "models": [self.raw]}), encoding="utf-8")
        self.resources = Mock(return_value={"available_ram_gib": 8, "free_vram_mib": 16000, "gpu_utilization_percent": 0})
        self.runtime = ModelRuntime(self.registry, self.root / "state", resources=self.resources, identify=Mock(return_value=None), terminate=Mock())

    def tearDown(self):
        self.temporary.cleanup()

    def test_venv_descendant_identity_rejects_recycled_parent_and_unrelated_process(self):
        from local_stack.runtime import verified_descendant
        identities = {10: {'created': '100', 'executable': 'launcher'}, 20: {'created': '101', 'executable': 'worker'}, 30: {'created': '90', 'executable': 'other'}}
        child = {'pid': 20, 'identity': identities[20]}
        parent = {'pid': 10, 'identity': identities[10]}
        self.assertTrue(verified_descendant(child, parent, identify=identities.get, parent_of=lambda pid: {20: 10}.get(pid)))
        self.assertFalse(verified_descendant(child, parent, identify=identities.get, parent_of=lambda pid: {20: 30}.get(pid)))
        identities[10] = {'created': '102', 'executable': 'recycled-parent'}
        self.assertFalse(verified_descendant(child, parent, identify=identities.get, parent_of=lambda pid: {20: 10}.get(pid)))
        recycled = {'pid': 10, 'identity': identities[10]}
        self.assertFalse(verified_descendant(child, recycled, identify=identities.get, parent_of=lambda pid: {20: 10}.get(pid)))

    def test_status_resource_samples_have_freshness_provenance(self):
        self.runtime._resource_sample_lock.acquire()
        self.runtime._refresh_status_resources()
        self.assertFalse(self.runtime.resources_stale)
        self.assertIsNotNone(self.runtime.resources_sampled_at)
        cached = self.runtime.last_resources
        self.resources.side_effect = StackError('telemetry unavailable', 503)
        self.runtime._resource_sample_lock.acquire()
        self.runtime._refresh_status_resources()
        self.assertTrue(self.runtime.resources_stale)
        self.assertEqual(self.runtime.last_resources, cached)

    def test_status_distinguishes_resident_loading_ready_and_replaced(self):
        identity = {'created': '123', 'executable': self.raw['engine']}
        self.runtime.identify.return_value = identity
        self.runtime.record = {'pid': 12, 'identity': identity, 'model': self.raw['id'], 'context': 8192, 'ready': False}
        with self.runtime._resource_sample_lock:
            loading = self.runtime.status()
            self.assertEqual(loading['active_model'], self.raw['id'])
            self.assertIs(loading['model_ready'], False)
            self.runtime.record['ready'] = True
            self.assertIs(self.runtime.status()['model_ready'], True)
            self.runtime.identify.return_value = {'created': '124', 'executable': self.raw['engine']}
            gone = self.runtime.status()
        self.assertIsNone(gone['active_model'])
        self.assertIs(gone['model_ready'], False)

    def test_client_observation_deadlines_are_separate_from_actions(self):
        from local_stack.client import StackClient
        client = StackClient(state_dir=self.root / 'state')
        client._request = Mock(return_value={'data': []})
        client.status()
        self.assertEqual(client._request.call_args.kwargs['timeout'], 2)
        client.models()
        self.assertEqual(client._request.call_args.kwargs['timeout'], 2)
        client.benchmark('saluki27b')
        self.assertNotIn('timeout', client._request.call_args.kwargs)
        client.stop_stack('generation-1')
        self.assertEqual(client._request.call_args.kwargs['timeout'], 20)

    def test_shutdown_seals_all_future_admissions_after_intent(self):
        self.runtime._stop_current = Mock()
        result = self.runtime.shutdown_stack(lambda: {'status': 'stopping', 'generation': 'g'})
        self.assertEqual(result['status'], 'stopping')
        self.assertEqual(self.runtime.admission_state, 'stopping')
        for action in (lambda: self.runtime.load('saluki27b'), lambda: self.runtime.configure('saluki27b', 4096), self.runtime.stop, lambda: self.runtime.acquire('benchmark'), lambda: self.runtime.acquire('inference')):
            with self.assertRaises(StackError):
                action()
        self.assertFalse(self.runtime.lock.locked())

    def test_busy_shutdown_refuses_and_keeps_admission_open(self):
        self.runtime.acquire('benchmark')
        try:
            submit = Mock()
            with self.assertRaises(StackError) as error:
                self.runtime.shutdown_stack(submit)
            self.assertEqual(error.exception.status, 409)
            submit.assert_not_called()
            self.assertEqual(self.runtime.admission_state, 'open')
        finally:
            self.runtime.release()

    def test_backend_still_processing_refuses_shutdown_and_reopens_admission(self):
        self.runtime._stop_current = Mock(side_effect=StackError('backend still computing', 409))
        submit = Mock()
        with self.assertRaises(StackError):
            self.runtime.shutdown_stack(submit)
        submit.assert_not_called()
        self.assertEqual(self.runtime.admission_state, 'open')

    def test_cancelled_backend_blocks_ready_model_reuse(self):
        model = self.runtime.find_model('saluki27b')
        identity = {'executable': model['engine'], 'created': '1'}
        self.runtime.record = {'pid': 42, 'identity': identity, 'model': 'saluki27b', 'context': model['context']}
        self.runtime.identify.return_value = identity
        self.runtime._check_health = Mock()
        self.runtime._backend_idle = Mock(side_effect=StackError('busy', 409))
        with self.assertRaises(StackError) as error:
            self.runtime.ensure_loaded('saluki27b')
        self.assertEqual(error.exception.status, 409)

    def test_normalized_context(self):
        self.assertEqual(normalize_context(50000), 50176)
        self.assertEqual(normalize_context(150000), 150016)

    def test_relative_engine_resolves_against_repository_not_cwd(self):
        self.raw["engine"] = "llama-server.exe"
        self.registry.write_text(json.dumps({"schema_version": 1, "models": [self.raw]}))
        self.assertEqual(load_registry(self.registry)["models"][0]["engine"], str(self.root / "llama-server.exe"))

    def test_registry_rejects_launch_injection(self):
        for field, value in (("id", "../escape"), ("engine", str(self.root / "powershell.exe")), ("extra_args", ["--host", "0.0.0.0"]), ("gpu_layers", "99;bad"), ("reasoning_budget", -1), ("context_verified", "true")):
            with self.subTest(field=field), self.assertRaises(StackError):
                validate_model({**self.raw, field: value})

    def test_plan_has_loopback_and_no_secret_arguments(self):
        model = validate_model(self.raw)
        with patch.dict(os.environ, {"LLAMA_CPP_API_KEY": "secret-not-commandline"}):
            arguments = server_arguments(model, 8192, 18081)
        self.assertEqual(arguments[arguments.index("--host") + 1], "127.0.0.1")
        self.assertNotIn("--api-key", arguments)
        self.assertNotIn("secret-not-commandline", arguments)
        self.assertIn("--fit", arguments)
        self.assertIn("off", arguments)

    def test_projector_placement_defaults_to_gpu_and_supports_cpu(self):
        projector = str(self.root / "mmproj.gguf")
        raw = {**self.raw, "input": ["text", "image"], "mmproj": projector, "image_min_tokens": 256}
        default_args = server_arguments(validate_model(raw), 8192, 18081)
        self.assertEqual(default_args[default_args.index("-mm"):][:5], ["-mm", projector, "--mmproj-offload", "--image-min-tokens", "256"])
        self.assertNotIn("--no-mmproj-offload", default_args)
        self.assertEqual(server_arguments(validate_model({**raw, "mmproj_gpu": True}), 8192, 18081), default_args)

        cpu_args = server_arguments(validate_model({**raw, "mmproj_gpu": False}), 8192, 18081)
        self.assertNotIn("--mmproj-offload", cpu_args)
        self.assertEqual(cpu_args[cpu_args.index("-mm"):][:5], ["-mm", projector, "--no-mmproj-offload", "--image-min-tokens", "256"])
        self.assertEqual(["--mmproj-offload" if arg == "--no-mmproj-offload" else arg for arg in cpu_args], default_args)

    def test_projector_placement_requires_a_boolean_and_a_projector(self):
        raw = {**self.raw, "input": ["text", "image"], "mmproj": str(self.root / "mmproj.gguf")}
        for value in (None, 0, 1, "false", "--no-mmproj-offload", [], {}):
            with self.subTest(value=value), self.assertRaisesRegex(StackError, "mmproj_gpu must be boolean"):
                validate_model({**raw, "mmproj_gpu": value})
        for value in (False, True):
            with self.subTest(value=value), self.assertRaisesRegex(StackError, "mmproj_gpu requires an explicit projector"):
                validate_model({**self.raw, "mmproj_gpu": value})
        for flag in ("--mmproj-offload", "--no-mmproj-offload"):
            with self.subTest(flag=flag), self.assertRaisesRegex(StackError, "extra_args supports only"):
                validate_model({**raw, "extra_args": [flag]})

    def test_profile_can_disable_context_shifting_explicitly(self):
        model = validate_model({**self.raw, "extra_args": ["--no-context-shift"]})
        self.assertIn("--no-context-shift", server_arguments(model, 8192, 18081))
        with self.assertRaises(StackError):
            validate_model({**self.raw, "extra_args": ["--context-shift"]})

    def test_auto_fit_omits_ngl_and_embeds_inkling_template_defaults(self):
        model = validate_model({**self.raw, "gpu_layers": "auto", "fit_target_mib": 2450, "reasoning_effort": "low", "reasoning_budget": 128, "temperature": 1.0})
        args = server_arguments(model, 8192, 18081)
        self.assertNotIn("-ngl", args)
        self.assertEqual(args[args.index("--fit-target") + 1], "2450")
        self.assertIn('{"reasoning_effort":"low"}', args)
        self.assertIn("--reasoning-budget", args)

    def test_admission_refuses_concurrency(self):
        self.runtime.acquire("inference")
        try:
            for action in (lambda: self.runtime.load("saluki27b"), lambda: self.runtime.configure("saluki27b", 4096), self.runtime.stop):
                with self.assertRaises(StackError) as error:
                    action()
                self.assertEqual(error.exception.status, 409)
        finally:
            self.runtime.release()

    def test_configure_persists_and_invalidates_old_context_evidence(self):
        result = self.runtime.configure("saluki27b", 5000)
        self.assertEqual(result["context"], 5120)
        self.assertFalse(self.runtime.all_models()[0]["context_verified"])
        reloaded = ModelRuntime(self.registry, self.root / "state", resources=self.resources)
        self.assertEqual(reloaded.find_model("saluki27b")["context"], 5120)

    def test_register_rejects_untrusted_engine_and_clears_evidence(self):
        second = fixture_model(self.root, "new-model")
        second["engine"] = str(self.root / "another" / "llama-server.exe")
        with self.assertRaises(StackError):
            self.runtime.register(second)
        second["engine"] = self.raw["engine"]
        result = self.runtime.register(second)["model"]
        self.assertEqual(result["validation"], "unverified")
        self.assertFalse(result["context_verified"])
        self.assertEqual(len(self.runtime.all_models()), 2)
        with self.assertRaises(StackError):
            self.runtime.register(second)

    def test_register_rejects_non_gguf_content(self):
        second = fixture_model(self.root, "broken")
        Path(second["path"]).write_bytes(b"NOPE")
        with self.assertRaises(StackError):
            self.runtime.register(second)

    def test_missing_target_preserves_existing_owned_model(self):
        self.runtime.record = {"pid": 42, "identity": {"executable": "a", "created": "1"}, "model": "old", "context": 8192}
        Path(self.raw["path"]).unlink()
        stop = self.runtime._stop_current = Mock()
        with self.assertRaises(StackError):
            self.runtime.ensure_loaded("saluki27b")
        stop.assert_not_called()

    def test_stale_pid_cannot_be_killed(self):
        self.runtime.record = {"pid": 42, "identity": {"executable": "old", "created": "1"}, "model": "saluki27b", "context": 8192}
        self.runtime.identify.return_value = {"executable": "new", "created": "2"}
        with self.assertRaises(StackError):
            self.runtime._stop_current()
        self.runtime.terminate.assert_not_called()

    def test_busy_backend_cannot_be_stopped(self):
        identity = {"executable": "owned", "created": "1"}
        self.runtime.record = {"pid": 42, "identity": identity, "model": "saluki27b", "context": 8192}
        self.runtime.identify.return_value = identity
        self.runtime._backend_idle = Mock(side_effect=StackError("busy", 409))
        with self.assertRaises(StackError):
            self.runtime._stop_current()
        self.runtime.terminate.assert_not_called()

    def test_startup_repeated_low_ram_aborts_only_new_process(self):
        model = validate_model(self.raw)
        child = Mock(pid=42)
        child.poll.return_value = None
        self.runtime.spawn = Mock(return_value=child)
        self.runtime.identify.return_value = {"executable": self.raw["engine"], "created": "1"}
        self.runtime._listener_present = Mock(return_value=False)
        self.runtime._check_health = Mock(side_effect=urllib.error.URLError("not ready"))
        self.runtime.sleep = Mock()
        self.resources.side_effect = [
            {"available_ram_gib": 8, "free_vram_mib": 16000, "gpu_utilization_percent": 0},
            {"available_ram_gib": 1, "free_vram_mib": 8000, "gpu_utilization_percent": 50},
            {"available_ram_gib": 1, "free_vram_mib": 8000, "gpu_utilization_percent": 50},
        ]
        with patch.dict(os.environ, {"LLAMA_CPP_API_KEY": "backend-key"}), self.assertRaises(StackError) as error:
            self.runtime._start(model, 8192)
        self.assertIn("during model loading", str(error.exception))
        self.runtime.terminate.assert_called_once()
        self.assertIsNone(self.runtime.record)
        self.assertEqual(self.runtime.spawn.call_args.kwargs["env"]["LLAMA_API_KEY"], "backend-key")

    def test_failed_switch_attempts_previous_profile_rollback(self):
        old = validate_model(self.raw)
        identity = {"executable": old["engine"], "created": "1"}
        self.runtime.record = {"pid": 42, "identity": identity, "model": "old-id", "context": 8192, "profile": old}
        def stop():
            self.runtime.record = None
        self.runtime._stop_current = Mock(side_effect=stop)
        self.runtime._start = Mock(side_effect=[StackError("target failed", 503), None])
        with self.assertRaises(StackError):
            self.runtime.ensure_loaded("saluki27b")
        self.assertEqual(self.runtime._start.call_count, 2)
        self.assertEqual(self.runtime._start.call_args.args, (old, 8192))

    def test_inference_cannot_inject_proxy_routing_or_remote_fetch(self):
        model = validate_model(self.raw)
        for field in ("api_base", "api_key", "custom_llm_provider", "metadata", "extra_headers", "base_url", "api_version"):
            with self.subTest(field=field), self.assertRaises(StackError):
                prepare_chat({"messages": [], field: "injected"}, model)
        image_model = {**model, "input": ["text", "image"]}
        remote = {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "http://127.0.0.1/private"}}]}]}
        with self.assertRaises(StackError):
            prepare_chat(remote, image_model)
        inline = {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw=="}}]}]}
        self.assertEqual(prepare_chat(inline, image_model)["max_tokens"], 2048)

    def test_cli_snapshot_flag_is_forwarded(self):
        from local_stack.__main__ import main
        with patch("local_stack.tui.run", return_value=0) as run:
            self.assertEqual(main(["ui", "--snapshot", "--registry", str(self.registry)]), 0)
        self.assertTrue(run.call_args.kwargs["snapshot"])
        self.assertEqual(run.call_args.kwargs["registry_path"], str(self.registry))

    def test_authenticated_http_redirects_disabled(self):
        from local_stack.runtime import NoRedirect
        import urllib.request
        request = urllib.request.Request("http://127.0.0.1/local", headers={"Authorization": "Bearer private"})
        with self.assertRaises(urllib.error.HTTPError):
            NoRedirect().redirect_request(request, None, 302, "redirect", {}, "https://external.example")

    def test_configure_state_write_failure_is_transactional(self):
        with patch("local_stack.runtime.atomic_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.runtime.configure("saluki27b", 4096)
        self.assertEqual(self.runtime.find_model("saluki27b")["context"], 8192)

    def test_chat_output_budget_and_runtime_override_rejection(self):
        model = validate_model(self.raw)
        self.assertEqual(prepare_chat({"messages": []}, model)["max_tokens"], 2048)
        for body in ({"messages": [], "max_tokens": 999999}, {"messages": [], "n": 2}, {"messages": [], "model_path": "elsewhere"}, {"messages": [], "stream": "true"}):
            with self.assertRaises(StackError):
                prepare_chat(body, model)


if __name__ == "__main__":
    unittest.main()
