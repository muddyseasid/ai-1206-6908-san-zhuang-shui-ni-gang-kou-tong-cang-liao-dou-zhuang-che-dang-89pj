"""Unit tests for partial-feature scoring when the water probe is offline."""

import unittest

from silo_hopper_index.silo_load_scorer import (
    LoadCandidateSample,
    ScorerPolicy,
    SiloLoadScorerService,
)


def _fitted_scorer() -> SiloLoadScorerService:
    scorer = SiloLoadScorerService(ScorerPolicy(ood_energy_threshold=8.0))
    scorer.fit_baseline(
        [
            {"discharge_tph": 200.0, "moisture_pct": 0.28, "dew_margin_c": 6.0, "baghouse_dp_kpa": 1.2, "silo_head_m": 18.0},
            {"discharge_tph": 220.0, "moisture_pct": 0.24, "dew_margin_c": 6.8, "baghouse_dp_kpa": 1.1, "silo_head_m": 20.0},
            {"discharge_tph": 185.0, "moisture_pct": 0.34, "dew_margin_c": 5.2, "baghouse_dp_kpa": 1.4, "silo_head_m": 16.0},
        ]
    )
    return scorer


class TestPartialFeatureScoring(unittest.TestCase):
    """A dark moisture probe must be scored on remaining readings, never on defaults."""

    def test_none_readings_propagate_as_missing_features(self) -> None:
        sample = LoadCandidateSample(
            "Q1:S04-H01", "S04-H01", 200.0, None, None, 1.25, 18.0
        )
        self.assertTrue(sample.sensor_offline)
        self.assertEqual(sample.missing_features, ("moisture_pct", "dew_margin_c"))
        self.assertIsNone(sample.as_feature_dict()["moisture_pct"])
        self.assertIsNone(sample.as_feature_dict()["dew_margin_c"])

    def test_offline_sample_scores_without_imputed_defaults(self) -> None:
        scorer = _fitted_scorer()
        offline = LoadCandidateSample("Q1:OFF", "S04-H01", 200.0, None, None, 1.25, 18.0)
        card = scorer.score_single(offline)
        self.assertTrue(card.sensor_offline)
        self.assertEqual(card.missing_features, ("moisture_pct", "dew_margin_c"))
        # Only the three surviving features contribute z-scores.
        self.assertEqual(
            sorted(name for name, _ in card.zscores),
            ["baghouse_dp_kpa", "discharge_tph", "silo_head_m"],
        )
        self.assertFalse(card.is_ood_rejected)
        self.assertGreater(card.calibrated_prob, 0.0)

    def test_offline_score_differs_from_default_imputation(self) -> None:
        # Prove the old default-fill behavior (0.5 / 4.0) is no longer applied:
        # the offline card must differ from an otherwise identical card whose
        # missing readings were fabricated as the legacy defaults.
        scorer = _fitted_scorer()
        offline = LoadCandidateSample("Q1:OFF", "S04-H01", 200.0, None, None, 1.25, 18.0)
        legacy_filled = LoadCandidateSample("Q1:FILL", "S04-H01", 200.0, 0.5, 4.0, 1.25, 18.0)
        offline_card = scorer.score_single(offline)
        filled_card = scorer.score_single(legacy_filled)
        self.assertNotAlmostEqual(
            offline_card.raw_logit, filled_card.raw_logit, places=9
        )

    def test_offline_hopper_with_extreme_remaining_readings_is_ood_rejected(self) -> None:
        scorer = _fitted_scorer()
        extreme = LoadCandidateSample("Q1:OOD", "S04-H09", 470.0, None, None, 4.8, 2.0)
        card = scorer.score_single(extreme)
        self.assertTrue(card.sensor_offline)
        self.assertTrue(card.is_ood_rejected)
        self.assertEqual(card.calibrated_prob, 0.0)

    def test_full_feature_sample_keeps_legacy_behavior(self) -> None:
        scorer = _fitted_scorer()
        full = LoadCandidateSample("Q1:FULL", "S01-H01", 210.0, 0.27, 6.4, 1.22, 19.0)
        card = scorer.score_single(full)
        self.assertFalse(card.sensor_offline)
        self.assertEqual(card.missing_features, ())
        self.assertEqual(len(card.zscores), 5)

    def test_batch_invariance_holds_with_offline_samples(self) -> None:
        scorer = _fitted_scorer()
        offline = LoadCandidateSample("Q1:OFF", "S04-H01", 200.0, None, None, 1.25, 18.0)
        full = LoadCandidateSample("Q1:FULL", "S01-H01", 210.0, 0.27, 6.4, 1.22, 19.0)
        single = scorer.score_single(offline)
        batch = scorer.score_batch([full, offline, full])
        self.assertAlmostEqual(single.raw_logit, batch[1].raw_logit, places=12)
        self.assertTrue(batch[1].sensor_offline)
        self.assertFalse(batch[0].sensor_offline)


if __name__ == "__main__":
    unittest.main()
