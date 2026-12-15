#!/usr/bin/env bash
# Self-chain: GitHub schedule triggers get delayed/dropped
# (2026-12-13 and 2026-12-15 the afternoon window never fired),
# so a loop ending before close dispatches its own successor
# instead of relying on the second cron.
# Env: WINDOW_END (epoch, required), CHAIN_WORKFLOW (default
# collect-and-publish.yml; the proof workflow overrides it so the
# exact production code path can be exercised without touching
# the collector), GH_TOKEN (required by gh).
set -u
NOW=$(date -u +%s)
REMAINING=$(( (WINDOW_END - NOW) / 60 ))
if [ "$REMAINING" -gt 20 ]; then
  if [ "$REMAINING" -gt 330 ]; then REMAINING=330; fi
  echo "Chaining successor run for ${REMAINING} minutes."
  gh workflow run "${CHAIN_WORKFLOW:-collect-and-publish.yml}" --ref main -f run_minutes="$REMAINING" || echo "chain dispatch failed; backup check will cover"
else
  echo "No chain: ${REMAINING} minutes to window end."
fi
