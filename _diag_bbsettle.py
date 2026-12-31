from prediction_tracker import (
    settle_basketball_predictions,
    settle_basketball_caution_predictions,
)

print("dry-run:", settle_basketball_predictions(dry_run=True))
settle_basketball_caution_predictions(dry_run=True)
print("--- applying ---")
print("applied:", settle_basketball_predictions(dry_run=False))
settle_basketball_caution_predictions(dry_run=False)
