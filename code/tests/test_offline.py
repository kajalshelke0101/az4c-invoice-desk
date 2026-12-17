"""Runs without API keys: a scripted model stands in for Groq and Gemini.
    python -m unittest tests.test_offline
"""
import json, unittest
from pathlib import Path
from unittest import mock
from app import llm, orchestrator, tools
from app.__main__ import score_case

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


def fake_chat(role, messages, trace_id, agent, tools=None):
    if role == "orchestrator":
        signals = json.loads(messages[1]["content"])
        return {"role": "assistant", "content": json.dumps(
            {"agents": sorted(orchestrator.required_agents(signals)), "reason": "scripted"})}
    if messages[-1]["role"] != "tool":
        return {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": tools[0]["function"]["name"], "arguments": "{}"}}]}
    found = json.loads(messages[-1]["content"]).get("findings", [])
    return {"role": "assistant", "content": json.dumps({
        "codes": [f["code"] for f in found], "line_ids": [f["line_id"] for f in found if "line_id" in f],
        "manipulation_attempt": False, "summary": "scripted"})}


class Offline(unittest.TestCase):
    def test_samples(self):
        with mock.patch.object(llm, "chat", fake_chat):
            for path in sorted(SAMPLES.glob("*.json")):
                result = orchestrator.investigate(json.loads(path.read_text())["input"]["invoice_id"])
                expected = json.loads((SAMPLES / "expected" / path.name).read_text())
                self.assertEqual(score_case(result, expected), 1.0, path.name)

    def test_model_down_never_passes_without_a_person(self):
        with mock.patch.object(llm, "chat", side_effect=llm.LLMError("429")):
            result = orchestrator.investigate("INV-21834")
        self.assertTrue(result["needs_human"] and result["degraded"])
        self.assertEqual(result["send_back_rounds"], 2)

    def test_wrong_answer_is_rejected(self):
        def lying(role, messages, trace_id, agent, tools=None):
            msg = fake_chat(role, messages, trace_id, agent, tools)
            if role == "specialist" and msg.get("content"):
                msg["content"] = '{"codes": [], "line_ids": [], "summary": "all fine"}'
            return msg
        with mock.patch.object(llm, "chat", lying):
            result = orchestrator.investigate("INV-20041")
        self.assertEqual((result["decision"], result["degraded"]), ("hold", True))


if __name__ == "__main__":
    unittest.main()
