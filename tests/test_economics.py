"""Offline checks for Disputa, including the first 29 requests."""
import json
import unittest

from economics.metrics import validate
from economics.report import quantile, server
from economics.run import (CASES, HEADER, HERE, MODELS, classify, context_for,
                           read_jsonl, run, schedule)


class EconomicsTests(unittest.TestCase):
    def setUp(self):
        self.case = next(read_jsonl(CASES))
        self.ctx = context_for(self.case)
        self.item = dict(users=5, tickets=6, ref="E1", next_step="Проверить переход")
        self.answer = dict(status="ok", items=[self.item], message="Кнопка не реагирует")
        self.row = dict(model=MODELS[0], returned=MODELS[0], http=200,
                        usage=dict(prompt_tokens=477, completion_tokens=86),
                        billing={HEADER: "0.000028735"}, answer=self.answer, finish="stop")

    def test_bad_output_is_not_api_failure(self):
        self.assertEqual(classify(self.row, self.ctx), "solved")
        self.answer["message"] = "Нет данных за период."
        self.assertEqual(classify(self.row, self.ctx), "contradiction")
        self.answer["items"] = []
        self.assertEqual(classify(self.row, self.ctx), "contract_error")
        self.row.pop("answer")
        self.assertEqual(classify(self.row, self.ctx), "invalid_json")

    def test_mismatch_and_error(self):
        self.item["users"] = 6
        self.assertEqual(classify(self.row, self.ctx), "contract_error")
        self.row["billing"] = {}
        self.assertEqual(classify(self.row, self.ctx), "billing_error")
        self.row["billing"][HEADER] = "0.02"
        self.assertEqual(classify(self.row, self.ctx), "billing_error")
        self.row["http"] = 429
        self.assertEqual(classify(self.row, self.ctx), "api_error")

    def test_no_retry(self):
        requests = []

        def send(body, key):
            requests.append(json.loads(body))
            return 500, {}, b""

        row = run(self.case, MODELS[0], 1, 1, "fake", send)
        self.assertEqual(row["status"], "api_error")
        self.assertEqual(len(requests), 1)
        self.assertNotIn("audit", requests[0]["messages"][1]["content"])

    def test_statistics(self):
        self.assertAlmostEqual(quantile([9, 1, 5, 3], .95), 8.4)
        self.assertEqual(quantile([9, 1, 5, 3], .5), 4)
        self.assertIsNone(server([dict(status="invalid_json")]))
        self.assertEqual(len(list(schedule())), 480)
        with self.assertRaises(ValueError):
            validate([])

    def test_saved_data(self):
        path = HERE / "runs.jsonl"
        if not path.exists():
            self.skipTest("Нет результатов")
        rows = list(read_jsonl(path))
        validate(rows)
        self.assertEqual(sum(r["valid"] for r in rows[:29]), 23)
        self.assertEqual([r["case"] for r in rows[:29] if not r["valid"]], [1,2,4,5,6,8])

    def test_cached_charge_and_all_launches(self):
        from decimal import Decimal
        from economics.run import HEADER

        rows = list(read_jsonl(HERE / "runs.jsonl"))
        cached = rows[17]
        usage = cached["usage"]
        hits = usage["prompt_tokens_details"]["cached_tokens"]
        charge = ((usage["prompt_tokens"] - hits) * Decimal("0.17")
                  + hits * Decimal("0.09")
                  + usage["completion_tokens"] * Decimal("0.36")) / 1_000_000
        self.assertEqual(charge, Decimal(cached["billing"][HEADER]))
        total = sum(Decimal(row["billing"][HEADER]) for row in rows)
        self.assertEqual(round(total, 9), Decimal("0.057792573"))
        self.assertEqual(sum(r["valid"] for r in rows), 431)
