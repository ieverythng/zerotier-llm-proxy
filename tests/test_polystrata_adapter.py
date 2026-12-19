"""No native processes, live ports, model assets, credentials or profile writes."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from local_stack import poly_profile as p
from local_stack.registry import StackError, validate_model
from local_stack.request_flow import parse_backend_metrics
from local_stack.runtime import ModelRuntime, server_arguments
from local_stack.poly_memory import aggregate_pid, WddmProcessMemory


class ProfileTests(unittest.TestCase):
    def test_not_http_registerable_or_renamable(self):
        for item in (
            p.profile(),
            dict(id=p.MODEL, path="a.gguf", engine="llama-server.exe"),
        ):
            with self.assertRaises(StackError):
                validate_model(item)
        with self.assertRaises(StackError):
            p.launch_args(dict(p.profile(), context=8192), p.CTX, 18081, "owner")
        with self.assertRaises(StackError):
            p.launch_args(p.profile(), p.CTX, 18081, None)

    def test_fresh_state_is_opt_in(self):
        registry = {"models": []}
        p.register(registry, Path("synthetic"), None)
        p.register(registry, Path("synthetic"), "test")
        self.assertEqual(registry["models"], [])

    def test_worker_executable_is_not_a_trusted_llama_server(self):
        r = SimpleNamespace(base_registry={"models": [p.profile()]})
        self.assertEqual(ModelRuntime._trusted_engines(r), set())
        with self.assertRaisesRegex(StackError, "llama.cpp launcher"):
            server_arguments(p.profile(), p.CTX, 18081)

    @unittest.skipUnless(os.name == "nt", "supervised Windows activation")
    def test_missing_optional_drive_does_not_replace_or_block_classic(self):
        with TemporaryDirectory() as folder, patch.object(p, "ROOT", Path(folder).resolve()):
            state = p.ROOT / ".runtime/local-stack"
            state.mkdir(parents=True)
            flag = state / "enable-unbound-fast"
            flag.write_bytes(b"poly.16/pi-v3/150016\n")
            registry = {"models": [{"id": "classic"}]}
            for failure in (FileNotFoundError(), StackError("wrong artifact", 503)):
                with patch.object(p, "fingerprint", side_effect=failure):
                    p.register(registry, state, "generation")
                self.assertEqual(registry["models"], [{"id": "classic"}])
            with patch.object(p, "fingerprint", return_value=[]):
                p.register(registry, state, "generation")
            self.assertEqual(registry["models"], [{"id": "classic"}, p.profile()])

    def test_pid_counter_rejects_mismatches_and_duplicates(self):
        samples = [("pid_123_luid", 0, 100), ("pid_12_luid", 0, 1048576)]
        self.assertEqual(aggregate_pid(12, "shared", samples)["mib"], 1)
        self.assertIsNone(aggregate_pid(12, "shared", samples * 2)["mib"])
        query = SimpleNamespace(collect=lambda: {"shared": samples, "dedicated": samples},
                                close=lambda: None)
        owned = iter([True, True, False])
        with WddmProcessMemory(12, query_factory=lambda _: query, identity_check=lambda: next(owned)) as m:
            self.assertIsNone(m.sample()["shared_mib"])

    def test_backend_metrics_distinct_no_ambiguity(self):
        self.assertEqual(
            parse_backend_metrics(
                "polystrata:requests_processing 1\npolystrata:tokens_predicted_total 123"
            ),
            {"processing": 1, "generated_tokens_total": 123},
        )
        with self.assertRaises(ValueError):
            parse_backend_metrics(
                "polystrata:requests_processing 0\nllamacpp:requests_processing 1"
            )

    def test_wrong_listener_rejected_before_backend_auth(self):
        r = SimpleNamespace(
            supervisor_generation="g",
            child=SimpleNamespace(pid=2, poll=lambda: None),
            record={"pid": 2, "identity": "worker"},
            identify=lambda pid: "worker",
            backend_port=18081,
        )
        with patch(
            "local_stack.runtime.listener_process",
            return_value={"pid": 99, "identity": "other"},
        ):
            with self.assertRaisesRegex(StackError, "owner is unverified"):
                ModelRuntime._verify_native_owner(r)

    def test_detached_fixed_profile(self):
        a = p.profile()
        a["input"].clear()
        self.assertEqual(p.profile()["input"], ["text", "image"])
        with self.assertRaises(StackError):
            ModelRuntime._context(p.profile(), 200192)


try:
    from local_stack.poly_serve import Codec, parse, generate, plan, last_timings
    from local_stack.poly_native import NativeUsage, Worker
except ModuleNotFoundError as e:
    if e.name not in {"PIL", "jinja2", "psutil", "tokenizers"}:
        raise
    Codec = None


@unittest.skipIf(Codec is None, "optional PolyStrata Python packages are not installed")
class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.codec = object.__new__(Codec)
        self.codec.tool = 200009
        self.codec.decode = lambda ids: bytes(ids).decode()
        self.codec.render = lambda body: [1, 2]
        self.worker = SimpleNamespace(codec=self.codec)
        self.req = dict(
            model=p.MODEL,
            messages=[dict(role="user", content="synthetic")],
            max_tokens=300,
        )

    def test_private_tokens_and_truncated_tool_never_exposed(self):
        raw = [
            200001,
            200008,
            *b"private",
            200010,
            200001,
            200004,
            *b"ok",
            200010,
            200006,
        ]
        choice = self.codec.answer(raw, "stop", 1)["choices"][0]
        self.assertEqual(choice["message"], {"role": "assistant", "content": "ok"})
        for incomplete in (
            [200001, 200008, *b"hidden"],
            [200001, *b"lookup", 200009, *b"{"],
        ):
            msg = self.codec.answer(incomplete, "length", 1)["choices"][0]["message"]
            self.assertEqual(msg, {"role": "assistant", "content": None})

    def test_named_function_requires_explicit_declaration(self):
        data = json.dumps(dict(name="lookup", args={"key": "a"})).encode()
        tokens = [200001, *b"lookup", 200009, *data, 200010, 200006]
        self.worker.gen = lambda *args: ("stop", tokens, NativeUsage(2, 1, len(tokens), 5, 800))
        with self.assertRaisesRegex(ValueError, "unadvertised tool"):
            generate(self.worker, parse(self.worker, self.req))
        declared = [
            {
                "type": "function",
                "function": {"name": "lookup", "parameters": {"type": "object"}},
            }
        ]
        choice, usage = generate(
            self.worker, parse(self.worker, dict(self.req, tools=declared))
        )
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertEqual(usage["prompt_tokens"], 2)
        self.assertEqual(usage["prompt_tokens_details"], {"cached_tokens": 1})
        self.assertEqual(usage["total_tokens"], len(tokens) + 2)
        self.assertEqual(
            json.loads(choice["message"]["tool_calls"][0]["function"]["arguments"]),
            {"key": "a"},
        )

    def test_native_done_is_the_only_source_of_usage_and_rate(self):
        from io import BytesIO
        w = Worker([], {}, None, None, None)
        w.child = SimpleNamespace(stdin=BytesIO())
        w.owned = lambda: None
        for expected in [0, 3, 5]:
            lines = iter([f"RESUME {expected}", "T 1", "T 2", "T 3",
                          f"DONE 3 5 1.5 25 stop 0 0 {expected}"])
            w.line = lambda _: next(lines)
            _, _, u = w.gen([1] * 5, 3, 0)
            self.assertEqual(u.openai()["prompt_tokens_details"]["cached_tokens"], expected)
            self.assertEqual(u.timings()["predicted_per_second"], 80.0)
        self.assertEqual((w.prompt_total, w.reused_total, w.output_total), (7, 8, 9))
        one = NativeUsage(100, 0, 1, 50.1, 0)
        self.assertIsNone(one.timings()["predicted_per_second"])
        self.assertRegex(one.completion_id(), r"^chatcmpl-wu1-[a-f0-9]{32}-100-0-1-50100-0$")
        self.assertNotEqual(one.completion_id(), one.completion_id())
        for bad in [-1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                NativeUsage(8, 1, 100, 11, bad)

    def test_last_sample_is_numeric_and_failure_is_nonfatal(self):
        self.worker.last_usage = NativeUsage(123, 99, 81, 15, 1000)
        with patch('local_stack.poly_serve.atomic_json', side_effect=OSError) as save:
            result = last_timings(self.worker, 'chatcmpl-fixture', 1000)
        self.assertEqual(result['predicted_per_second'], 80)
        row = save.call_args.args[1]
        self.assertEqual(set(row), {'model','id','start','end','usage','timings'})
        self.assertEqual(row['timings']['prompt_n'], 24)

    def test_context_limit_temperature_and_no_network(self):
        for extra in (
            {"max_tokens": 10001},
            {"seed": "42 extra"},
            {"temperature": float("nan")},
            {"temperature": True},
            {"stop": ["a"]},
            {
                "messages": [
                    dict(
                        role="user",
                        content=[
                            dict(
                                type="image_url",
                                image_url={"url": "https://example.invalid/x.png"},
                            )
                        ],
                    )
                ]
            },
        ):
            with self.assertRaises(StackError):
                parse(self.worker, dict(self.req, **extra))
        self.codec.render = lambda body: [4] * 140017
        with self.assertRaises(StackError):
            parse(self.worker, self.req)

    def test_native_environment_is_minimal(self):
        with patch.dict(
            os.environ,
            {
                "SYSTEMROOT": "C:/Windows",
                "LLAMA_CPP_API_KEY": "fixture",
                "LOCAL_STACK_STOP_KEY": "other",
            },
        ):
            args, env = plan()
        self.assertNotIn("LLAMA_CPP_API_KEY", env)
        self.assertNotIn("LOCAL_STACK_STOP_KEY", env)
        self.assertIn("--no-draft", args)
        self.assertEqual(args[args.index("--max-context") + 1], "150016")
