"""T-A01~T-A14 — 이상 급증 탐지·원인 후보 5개(§6.6)."""

from __future__ import annotations

import json
import unittest

import support
from support import LedgerTest

from quota_pool_guard.burn import pick_top, score_causes
from quota_pool_guard.models import AnomalyCause
from quota_pool_guard.params import Thresholds

TH = Thresholds()
DAY = support.DAY


def event(at: int, *, pool: str | None = "cc-headless", cost: int = 100,
          input_tokens: int | None = None, lost: int | None = None,
          job: str | None = None, model: str | None = None) -> dict:
    return {"at": at, "pool": pool, "cost_nano": cost, "input_tokens": input_tokens,
            "output_tokens": 0, "cached_tokens": 0, "lost_tokens": lost, "job": job,
            "model": model}


class ScoreTest(unittest.TestCase):
    day_start = support.NOW - DAY
    day_end = support.NOW

    def scores(self, events, **kwargs):
        params = dict(day_start=self.day_start, day_end=self.day_end, prev_day_ppm=None,
                      day_ppm=60_000, breaker_open=False, thresholds=TH)
        params.update(kwargs)
        return score_causes(events, **params)

    def test_a01_no_events(self) -> None:
        scores = self.scores([])
        self.assertEqual(len(scores), 5)
        self.assertTrue(all(score.score <= 5 for score in scores))
        self.assertEqual(pick_top(scores)[0], "unknown")

    def test_a02_brief_share_scores_80(self) -> None:
        events = [event(self.day_start + 10, pool="duet-brief", cost=60),
                  event(self.day_start + 20, pool="cc-headless", cost=40)]
        scores = {score.cause: score for score in self.scores(events)}
        self.assertEqual(scores["brief_checkin"].score, 80)
        self.assertEqual(scores["brief_checkin"].evidence["share_ppm"], 600_000)

    def test_a03_model_effort_ratio(self) -> None:
        prior = [event(self.day_start - DAY + index, cost=1000) for index in range(4)]
        day = [event(self.day_start + index, cost=2500) for index in range(4)]
        scores = {score.cause: score for score in self.scores(prior + day)}
        self.assertEqual(scores["model_effort"].score, 80)
        self.assertEqual(scores["model_effort"].evidence["ratio_ppm"], 2_500_000)

    def test_a04_long_context_share(self) -> None:
        events = [event(self.day_start + 1, input_tokens=65, lost=35)]
        scores = {score.cause: score for score in self.scores(events)}
        self.assertEqual(scores["long_context"].score, 80)
        self.assertEqual(scores["long_context"].evidence["lost_share_ppm"], 350_000)

    def test_a05_breaker_open(self) -> None:
        events = [event(self.day_start + 1)]
        scores = {score.cause: score for score in self.scores(events, breaker_open=True)}
        self.assertEqual(scores["retry_storm"].score, 70)

    def test_a06_all_low_is_unknown(self) -> None:
        events = [event(self.day_start + 1, cost=10)]
        scores = self.scores(events)
        self.assertTrue(all(score.score < 20 for score in scores))
        top, confidence = pick_top(scores)
        self.assertEqual((top, confidence), ("unknown", "low"))

    def test_a07_confidence_high(self) -> None:
        prior = [event(self.day_start - DAY + index, cost=10) for index in range(5)]
        prior += [event(self.day_start - 2 * DAY + index, cost=10) for index in range(5)]
        prior += [event(self.day_start - 3 * DAY + index, cost=10) for index in range(5)]
        day = [event(self.day_start + index, cost=10) for index in range(25)]
        scores = {score.cause: score for score in self.scores(prior + day)}
        self.assertEqual(scores["brief_checkin"].confidence, "high")

    def test_a12_cause_order(self) -> None:
        events = [event(self.day_start + 1, pool="duet-brief", cost=50),
                  event(self.day_start + 2, pool="duet-routine", cost=50)]
        scores = self.scores(events)
        values = [score.score for score in scores]
        self.assertEqual(values, sorted(values, reverse=True))
        ties = [score.cause for score in scores if score.score == values[0]]
        order = [cause.value for cause in AnomalyCause]
        self.assertEqual(ties, sorted(ties, key=order.index))


class AnomalyLedgerTest(LedgerTest):
    def _spike_fixture(self, ledger, *, spike_ppm: int = 67_000, spike_day_offset: int = 1):
        used = 250_000
        ledger.record_snapshot(support.snapshot_input(weekly=used, at=self.now - 8 * DAY))
        for offset in range(7, 0, -1):
            step = spike_ppm if offset == spike_day_offset else 21_000
            used += step
            ledger.record_snapshot(
                support.snapshot_input(weekly=used, at=self.now - offset * DAY)
            )
        return used

    def test_a08_record_once_per_day(self) -> None:
        ledger = self.open_ledger()
        self._spike_fixture(ledger)
        first = ledger.detect_anomaly(now=self.now, record=True)
        second = ledger.detect_anomaly(now=self.now, record=True)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertEqual(support.row_count(ledger.store.raw, "anomalies"), 1)
        self.assertEqual(first.anomaly_id, second.anomaly_id)

    def test_a09_critical_severity(self) -> None:
        ledger = self.open_ledger()
        self._spike_fixture(ledger)
        anomaly = ledger.detect_anomaly(now=self.now)
        self.assertIsNotNone(anomaly)
        self.assertEqual(anomaly.severity, "critical")
        self.assertGreaterEqual(anomaly.ratio_ppm, 3_000_000)

    def test_a10_today_spike_ignored(self) -> None:
        ledger = self.open_ledger()
        used = self._spike_fixture(ledger, spike_ppm=21_000)
        ledger.record_snapshot(support.snapshot_input(weekly=used + 90_000, at=self.now))
        self.assertIsNone(ledger.detect_anomaly(now=self.now))

    def test_a11_two_days_insufficient(self) -> None:
        ledger = self.open_ledger()
        ledger.record_snapshot(support.snapshot_input(weekly=400_000, at=self.now - 2 * DAY))
        ledger.record_snapshot(support.snapshot_input(weekly=430_000, at=self.now - DAY))
        ledger.record_snapshot(support.snapshot_input(weekly=500_000, at=self.now))
        self.assertIsNone(ledger.detect_anomaly(now=self.now))
        self.assertIn("QPG-W005", ledger.take_warnings())

    def test_a13_record_appends_chain(self) -> None:
        ledger = self.open_ledger()
        self._spike_fixture(ledger)
        before = ledger.store.chain_tip()[0]
        anomaly = ledger.detect_anomaly(now=self.now, record=True)
        self.assertIsNotNone(anomaly)
        self.assertEqual(ledger.store.chain_tip()[0], before + 1)

    def test_a14_stored_top_cause_matches(self) -> None:
        ledger = self.open_ledger()
        self._spike_fixture(ledger)
        day = self.now - DAY
        for index in range(3):
            ledger.store.raw.execute(
                "INSERT INTO usage_events (event_id, at, source, source_key, pool, cost_nano,"
                " input_tokens, output_tokens, cached_tokens, lost_tokens, model, job,"
                " window_kind, raw_ref, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{index:032x}", day + index, "manual", f"{index + 1:064x}", "duet-brief",
                 100, 10, 5, 0, 0, "claude", "morning-brief", "weekly", None,
                 self.now * 1000),
            )
        anomaly = ledger.detect_anomaly(now=self.now, record=True)
        row = ledger.store.raw.execute(
            "SELECT causes_json, top_cause FROM anomalies WHERE anomaly_id = ?",
            (anomaly.anomaly_id,),
        ).fetchone()
        causes = json.loads(row["causes_json"])
        self.assertEqual(row["top_cause"], causes[0]["cause"])
        self.assertEqual(len(causes), 5)


if __name__ == "__main__":
    unittest.main()
