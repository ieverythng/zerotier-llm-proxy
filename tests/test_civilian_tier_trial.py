import hashlib
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from local_stack.civilian_tier_trial import run_tier


def physical():
    return {"at": time.time(), "ram_mib": 4000, "vram_mib": 3000}


def measures(text, *, completion=4, reused=0):
    return dict(text=text, prompt_actual=160, reused=reused, completion=completion,
                first_token_s=0.1, wall_s=2.0, prefill_ms=100, decode_ms=1900,
                prefill_tps=600.0, decode_tps=70.0)


class TierTrialTests(unittest.TestCase):
    def engine(self):
        def infer(prompt, **_):
            if "\n\n" in prompt:
                return measures(prompt.split("\n\n", 1)[1], completion=147, reused=13)
            return measures("MAPLE-472")
        return SimpleNamespace(context=8192, process=SimpleNamespace(poll=Mock(return_value=None)),
                               guard=SimpleNamespace(summary=Mock(return_value=(9, 3900, 2900, None))),
                               infer=Mock(side_effect=infer))

    def test_matched_fixed_workload_and_bounded_summary(self):
        prompts = []
        for _ in range(3):
            engine = self.engine()
            sample = Mock(side_effect=physical)
            summary = run_tier(engine, sample)
            calls = engine.infer.call_args_list
            self.assertEqual(len(calls), 2)
            for call in calls:
                self.assertEqual(call.kwargs, dict(cap=256, timeout=120, thinking=False))
            prompts.append([call.args[0] for call in calls])
            self.assertEqual(sample.call_count, 4)
            self.assertEqual(engine.guard.summary.call_count, 4)
            self.assertEqual(engine.process.poll.call_count, 4)
            ticket, copy = summary["cases"]
            self.assertEqual((ticket["case"], copy["case"]), ("ticket", "copy"))
            self.assertGreater(len(prompts[-1][1].split("\n\n", 1)[1].split()), 100)
            self.assertEqual(ticket["expected_sha256"], hashlib.sha256(b"MAPLE-472").hexdigest())
            self.assertTrue(ticket["correct"] and copy["correct"])
            self.assertEqual((copy["fresh_input"], copy["reused_input"], copy["actual_output"], copy["output_ceiling"]),
                             (147, 13, 147, 256))
            self.assertEqual((copy["first_token_s"], copy["wall_s"], copy["prefill_tps"], copy["decode_tps"]),
                             (0.1, 2.0, 600.0, 70.0))
            self.assertEqual((copy["min_ram_mib"], copy["min_vram_mib"]), (3900, 2900))
            encoded = json.dumps(summary, allow_nan=False)
            self.assertNotIn("MAPLE-472", encoded)
            self.assertNotIn("The library opens", encoded)
        self.assertEqual(prompts[0], prompts[1])
        self.assertEqual(prompts[1], prompts[2])

    def test_exact_scoring_does_not_change_metrics(self):
        engine = self.engine()
        engine.infer.side_effect = [dict(measures("MAPLE-472\n"), prefill_tps=None), measures("wrong")]
        short, long = run_tier(engine, physical)["cases"]
        self.assertFalse(short["correct"] or long["correct"])
        self.assertEqual(short["actual_output"], 4)
        self.assertIsNone(short["prefill_tps"])
        self.assertEqual(short["decode_tps"], 70.0)

    def test_memory_refusal_before_or_after_does_not_continue(self):
        low = dict(physical(), vram_mib=1)
        for sequence, count in (([low], 0), ([physical(), low], 1)):
            with self.subTest(count=count):
                engine = self.engine()
                with self.assertRaises(RuntimeError):
                    run_tier(engine, Mock(side_effect=sequence))
                self.assertEqual(engine.infer.call_count, count)

    def test_guard_fault_or_dead_process_stops_before_second_question(self):
        for fault in ("guard", "dead"):
            with self.subTest(fault=fault):
                engine = self.engine()
                if fault == "guard":
                    engine.guard.summary.side_effect = [(9, 3900, 2900, None), (10, 3900, 2900, "fault")]
                else:
                    engine.process.poll.side_effect = [None, 1]
                with self.assertRaises(RuntimeError):
                    run_tier(engine, physical)
                self.assertEqual(engine.infer.call_count, 1)

    def test_malformed_measurements_fail_closed(self):
        for invalid in ({"reused": 161}, {"completion": 257}, {"decode_tps": float("nan")}):
            with self.subTest(invalid=invalid):
                engine = self.engine()
                engine.infer.side_effect = None
                engine.infer.return_value = measures("MAPLE-472") | invalid
                with self.assertRaises(ValueError):
                    run_tier(engine, physical)
                self.assertEqual(engine.infer.call_count, 1)
