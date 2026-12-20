"""Offline checks for sampling, generation defaults, and paper scoring rules."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from extract_frames import indexed_samples, sample, targets, uniform_indices
from omnicompass_public_adapter import evaluate_public_predictions, render_prompt, scoring_ground_truth
from release_tools import evaluation_questions, parse_tasks, prompts, rows, score
from run_eval import build_content, load_predictions, parser, send_request, summary_rows, terminal


def question(task):
    row = {"question_id": f"test_{task}", "video_id": "test_video", "track": "VL",
           "task": task, "question": {"text": "Find the target.",
                                     "text_image": "Find the reference target."}}
    if task == "QA":
        row.update(ground_truth={"answer": "C"}, options=dict(zip("ABCDE", "12345")))
    elif task == "TG":
        row["ground_truth"] = {"start_time": 10, "end_time": 20}
    else:
        row.update(given_interval=[10, 20], ground_truth={
            "start_bbox": [100, 100, 300, 300], "end_bbox": [200, 200, 400, 400]})
    return row


def arguments(*extra):
    return parser().parse_args([
        "--data", "data", "--model", "test-model", "--track", "VL",
        "--api-base", "http://localhost:8000/v1", "--setting", "both",
        "--nframe", "32", "--output", "output", *extra,
    ])


class EvaluationContractTests(unittest.TestCase):
    def test_defaults_and_historical_override(self):
        self.assertEqual(arguments().max_completion_tokens, 32768)
        self.assertEqual(arguments().timeout, 1200)
        self.assertEqual(arguments("--max-completion-tokens", "8192").max_completion_tokens, 8192)

    def test_stg_is_opt_in_and_retains_distinct_ids(self):
        self.assertEqual(arguments().tasks, "TG,SG,QA")
        sg = question("SG")
        original = [question(task) for task in ("TG", "SG", "QA")]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "questions.jsonl").write_text("".join(json.dumps(q) + "\n" for q in original))
            (root / "videos.jsonl").write_text(json.dumps({
                "video_id": sg["video_id"], "duration_seconds": 150,
            }) + "\n")
            self.assertEqual(evaluation_questions(root), original)
            all_questions = evaluation_questions(root, tasks=parse_tasks("TG,SG,STG,QA"))
            (stg,) = evaluation_questions(root, tasks=parse_tasks("STG"))
            self.assertEqual(all_questions, [*original, stg])
            self.assertEqual(stg["source_question_id"], sg["question_id"])
            self.assertNotEqual(stg["question_id"], sg["question_id"])
            self.assertNotIn("given_interval", stg)
            self.assertEqual(stg["ground_truth"], scoring_ground_truth(sg))
            for setting in ("text", "text_image"):
                prompt = render_prompt(stg, setting, 150)
                self.assertIn(stg["question"][setting], prompt)
                self.assertNotIn("10 seconds", prompt)
                self.assertNotIn("20 seconds", prompt)
                self.assertNotIn("100, 100, 300, 300", prompt)
        for invalid in ("", "STG,STG", "STG,", "unknown"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_tasks(invalid)

    def test_stg_jgs_and_cs_remain_separate_from_existing_aggregates(self):
        original = [question(task) for task in ("TG", "SG", "QA")]
        sg = original[1]
        ground_truth = scoring_ground_truth(sg)
        stg = {**sg, "task": "STG", "question_id": "test_STG",
               "duration_seconds": 100, "ground_truth": ground_truth}

        def prediction(q, setting, answer):
            return {"question_id": q["question_id"], "setting": setting,
                    "raw_output": answer if isinstance(answer, str) else json.dumps(answer)}

        settings = ("text", "text_image")
        legacy_rows = [prediction(q, setting, scoring_ground_truth(q) if q["task"] != "QA" else "C")
                       for q in original for setting in settings]
        stg_rows = [
            prediction(stg, "text", {**ground_truth, "end_time": 15, "end_bbox": [0, 0, 10, 10]}),
            prediction(stg, "text_image", ground_truth),
        ]
        legacy = evaluate_public_predictions(original, legacy_rows)["tracks"]["VL"]
        mixed_report = evaluate_public_predictions([*original, stg], [*legacy_rows, *stg_rows])
        info = mixed_report["tracks"]["VL"]
        self.assertEqual(info["paired_cs"]["overall"], legacy["paired_cs"]["overall"])
        for task in ("TG", "SG", "QA"):
            self.assertEqual(info["paired_cs"]["tasks"][task], legacy["paired_cs"]["tasks"][task])
        self.assertEqual(mixed_report["parsed_predictions"][-2]["metrics"], {
            "tIoU": 0.5, "StartIoU": 1.0, "EndIoU": 0.0, "sIoU": 0.5, "JGS": 0.25,
        })
        self.assertEqual(info["main_metrics"]["text_target"]["STG_JGS"], 0.25)
        self.assertEqual(info["paired_cs"]["tasks"]["STG"]["value"], 0.25)
        stg_only = evaluate_public_predictions([stg], stg_rows)["tracks"]["VL"]
        self.assertIsNone(stg_only["paired_cs"]["overall"])
        self.assertIsNone(stg_only["main_metrics"]["text_target"]["Overall"])

    def test_stg_prompt_export_and_single_setting_score(self):
        sg = {**question("SG"), "track": "AV", "reference_image": "ref.png"}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "questions.jsonl").write_text(json.dumps(sg) + "\n")
            (root / "videos.jsonl").write_text(json.dumps({
                "video_id": sg["video_id"], "duration_seconds": 30, "video_path": "test.mp4",
                "has_audio": True,
            }) + "\n")
            args = {"track": "AV", "video_ids": [sg["video_id"]], "tasks": ("STG",)}
            prompts(root, root / "prompts", **args)
            text, image = rows(root / "prompts")
            self.assertEqual(text["source_question_id"], sg["question_id"])
            self.assertEqual(text["audio_source"], "test.mp4")
            self.assertIsNone(text["reference_image"])
            self.assertEqual(image["reference_image"], "ref.png")
            self.assertEqual(image["media_order"],
                             ["timestamped_video_frames", "audio", "reference_image", "prompt"])
            self.assertNotIn("ground_truth", image)
            self.assertNotIn("given_interval", image)
            answer = json.dumps(scoring_ground_truth(sg))
            prediction = {"question_id": image["question_id"], "setting": "text_image",
                          "raw_output": f"```json\n{answer}\n```"}
            (root / "predictions").write_text(json.dumps(prediction) + "\n")
            score(root, root / "predictions", root / "report", settings=("text_image",), **args)
            report = json.loads((root / "report").read_text())
            self.assertIsNone(report["tracks"]["AV"]["paired_cs"])
            self.assertFalse(report["parsed_predictions"][0]["canonical_format"])
            metrics = [r for r in summary_rows(report, "AV") if r["task"] == "STG"]
            self.assertEqual([r["metric"] for r in metrics], ["m_tIoU", "m_sIoU", "JGS"])
            for row in metrics:
                self.assertIsNone(row["cs"])
                self.assertIsNone(row["text"])
                self.assertEqual(row["text_image"], 1.0)

    def test_stg_empty_invalid_and_transport_states(self):
        stg = {**question("SG"), "task": "STG", "duration_seconds": 30,
               "ground_truth": scoring_ground_truth(question("SG"))}
        valid = {"question_id": stg["question_id"], "setting": "text_image",
                 "raw_output": json.dumps(stg["ground_truth"])}
        for answer, extra, parse_error in (
            ("", {}, "empty_output"),
            (json.dumps({**stg["ground_truth"], "end_time": 40}), {}, "invalid_stg"),
            (json.dumps({**stg["ground_truth"], "end_time": 10}), {}, "invalid_stg"),
            (json.dumps({**stg["ground_truth"], "start_time": "10"}), {}, "invalid_stg"),
            (json.dumps({**stg["ground_truth"], "start_bbox": [0, 0, 1001, 10]}), {}, "invalid_stg"),
            ("", {"error": "timeout", "error_kind": "transport"}, "timeout"),
            ("", {"error": "content_policy_violation", "error_kind": "content_policy"}, "content_policy_violation"),
        ):
            with self.subTest(answer=answer, extra=extra):
                report = evaluate_public_predictions([stg], [
                    {**valid, "setting": "text", "raw_output": answer, **extra}, valid,
                ])
                scored = report["parsed_predictions"][0]
                info = report["tracks"]["VL"]
                self.assertEqual(scored["score"], 0)
                self.assertEqual(scored["parse_error"], parse_error)
                self.assertEqual(info["complete"], extra.get("error_kind") != "transport")
                self.assertEqual(len(info["scoring_ids"]), 1 if extra else 2)
                paired = info["paired_cs"]["tasks"]["STG"]
                self.assertEqual(paired["value"], None if extra else 0)
                self.assertEqual(paired["scored_pairs"], 0 if extra else 1)

    def test_exact_sampling_count_and_no_model_specific_cap(self):
        for count in (32, 64, 128, 1024):
            schedule = uniform_indices(2400, count)
            self.assertEqual(len(schedule), count)
            self.assertEqual((schedule[0], schedule[-1]), (0, 2399))
        self.assertEqual(targets(2400, fps=1), list(range(2400)))

    def test_index_sampling_uses_decoded_frames_and_their_presentation_times(self):
        reader = MagicMock(origin=1)
        reader.stream.frames = 5
        pts = [10, 11, 14, 22, 36]
        reader.decoded_frames.return_value = [
            MagicMock(pts=t, time_base=0.1, is_corrupt=False) for t in pts]
        metadata = [r for _, r in indexed_samples(reader, 3)]
        self.assertEqual([r["frame_index"] for r in metadata], [0, 2, 4])
        self.assertEqual([r["pts"] for r in metadata], [10, 14, 36])
        self.assertAlmostEqual(metadata[1]["timestamp_sec"], 0.4)
        self.assertEqual(uniform_indices(2, 4), [0, 0, 1, 1])
        self.assertEqual(uniform_indices(5, 1), [2])
        reader.stream.frames = 6
        with self.assertRaisesRegex(ValueError, "decoder returned 5"):
            list(indexed_samples(reader, 3))

    def test_payload_retains_all_frames_and_actual_timestamps(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "frame.jpg").write_bytes(b"image-fixture")
            frames = [{"path": "frame.jpg", "timestamp_sec": i + 0.04} for i in range(1024)]
            content = build_content(root, {"duration_seconds": 1200}, question("QA"),
                                    "text", (root, {"frames": frames}), "base64")
            self.assertEqual(sum(item["type"] == "image_url" for item in content), 1024)
            self.assertEqual(content[0]["text"], "Timestamp: 0.04 seconds.")
            self.assertEqual(content[-3]["text"], "Timestamp: 1023.04 seconds.")

    def test_failed_reseek_reuses_only_a_recent_real_frame(self):
        reader = MagicMock(duration=20)
        reader.frame_at.side_effect = ValueError("Cannot seek into damaged GOP")
        image = object()
        prior = (image, {"timestamp_sec": 3, "pts": 75, "time_base": "1/25",
                         "decode_recovery": False})
        returned, row = sample(reader, 4, 3, "nearest", prior)
        self.assertIs(returned, image)
        self.assertEqual((row["timestamp_sec"], row["pts"], row["time_base"]),
                         (3, 75, "1/25"))
        self.assertTrue(row["reused_previous_frame"])
        for target, policy in ((4, "fail"), (9, "nearest")):
            with self.subTest(target=target, policy=policy), self.assertRaises(ValueError):
                sample(reader, target, 3, policy, prior)

    def test_exhaustion_stays_in_task_and_cs_denominators(self):
        for track in ("VL", "AV"):
            for task in ("TG", "SG", "QA"):
                q = {**question(task), "track": track}
                rows = [{"question_id": q["question_id"], "setting": setting,
                         "raw_output": "", "error": None, "response_meta": {
                             "finish_reason": "length",
                             "usage": {"completion_tokens": 32768}}}
                        for setting in ("text", "text_image")]
                with self.subTest(track=track, task=task):
                    report = evaluate_public_predictions([q], rows)
                    info = report["tracks"][track]
                    self.assertTrue(all(terminal(row) for row in rows))
                    self.assertTrue(info["complete"])
                    self.assertEqual(len(info["scoring_ids"]), 2)
                    self.assertEqual([r["score"] for r in report["parsed_predictions"]], [0, 0])
                    self.assertEqual(info["paired_cs"]["tasks"][task]["scored_pairs"], 1)
                    self.assertEqual(info["paired_cs"]["tasks"][task]["value"], 0)

    def test_parseable_truncation_keeps_legacy_score(self):
        q = question("QA")
        rows = [{"question_id": q["question_id"], "setting": setting, "raw_output": "C",
                 "error": None, "response_meta": {"finish_reason": "length"}}
                for setting in ("text", "text_image")]
        report = evaluate_public_predictions([q], rows)
        self.assertEqual([r["score"] for r in report["parsed_predictions"]], [1, 1])
        self.assertEqual(report["tracks"]["VL"]["paired_cs"]["tasks"]["QA"]["value"], 1)

    def test_exhaustion_is_not_retried_and_remains_terminal_on_resume(self):
        body = {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {"completion_tokens": 32768}}
        with patch("requests.Session") as session:
            response = MagicMock(status_code=200)
            response.json.return_value = body
            post = session.return_value.__enter__.return_value.post
            post.return_value = response
            result = send_request(arguments("--retries", "3"), "local-test-key", [],
                                  question("QA"), "text")
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.kwargs["json"]["max_completion_tokens"], 32768)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "predictions.jsonl"
            path.write_text(json.dumps(result) + "\n")
            saved = load_predictions(path, {(result["question_id"], "text")})
            self.assertTrue(terminal(saved[(result["question_id"], "text")]))

    def test_context_rejection_remains_incomplete_without_request_retry(self):
        q = question("QA")
        error = json.dumps({"error": {"code": "context_length_exceeded",
                                    "message": "Input plus output exceeds the context limit"}})
        with patch("requests.Session") as session:
            post = session.return_value.__enter__.return_value.post
            post.return_value = MagicMock(status_code=400, text=error)
            result = send_request(arguments("--retries", "3"), "local-test-key", [], q, "text")
            self.assertEqual(post.call_count, 1)
            self.assertFalse(terminal(result))
            self.assertEqual(result["error_kind"], "http")
        answer = {"question_id": q["question_id"], "setting": "text_image",
                  "raw_output": "C", "error": None}
        report = evaluate_public_predictions([q], [result, answer])
        info = report["tracks"]["VL"]
        self.assertFalse(info["complete"])
        self.assertEqual(len(info["scoring_ids"]), 1)
        self.assertEqual(len(info["transport_excluded_ids"]), 1)
        self.assertFalse(info["policy_excluded_ids"])


if __name__ == "__main__":
    unittest.main()
