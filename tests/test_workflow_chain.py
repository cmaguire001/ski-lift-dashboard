"""Validate the collect-and-publish workflow's self-chain logic.

The chain block is bash inside YAML, so these tests do two things:
1. Assert the workflow carries the pieces the chain needs
   (actions: write permission, GH_TOKEN env, chain block).
2. Execute the chain decision arithmetic in bash with fake
   timestamps and assert dispatch / no-dispatch and the
   run_minutes sizing for the cases that matter:
   - loop ends mid-afternoon -> chain sized to close
   - loop ends at close -> no chain
   - loop ends with <=20 min left -> no chain (not worth a run)
   - loop ends early morning -> chain capped at 330 minutes
"""

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "collect-and-publish.yml"
SCRIPT = ROOT / "scripts" / "chain_successor.sh"

def _extract_chain_snippet():
    """Execute the shipped script with only the dispatch line
    replaced by an echo, NOW/WINDOW_END injected from argv."""
    lines = SCRIPT.read_text().splitlines()
    block = []
    for line in lines:
        s = line.strip()
        if s.startswith("#") or s.startswith("set "):
            continue
        if s.startswith("gh workflow run"):
            block.append('echo "CHAIN $REMAINING"')
            continue
        if s.startswith('echo "Chaining'):
            continue
        if s.startswith('echo "No chain'):
            block.append('echo "NOCHAIN"')
            continue
        block.append(s)
    body = "\n".join(block)
    return "NOW=$1\nWINDOW_END=$2\n" + body.replace(
        "NOW=$(date -u +%s)", ":")


# 2026-12-15 23:30 UTC (4:30pm MST close) as epoch anchor.
CLOSE = 1797377400


def chain_decision(now_epoch, close_epoch=CLOSE):
    out = subprocess.run(
        ["bash", "-c", _extract_chain_snippet(), "chain", str(now_epoch),
         str(close_epoch)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if out == "NOCHAIN":
        return None
    kind, minutes = out.split()
    assert kind == "CHAIN"
    return int(minutes)


class WorkflowShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text()

    def test_actions_write_permission(self):
        self.assertIn("actions: write", self.text)

    def test_gh_token_env(self):
        self.assertIn("GH_TOKEN: ${{ github.token }}", self.text)

    def test_chain_block_present(self):
        script = SCRIPT.read_text()
        self.assertIn("gh workflow run", script)
        self.assertIn('run_minutes="$REMAINING"', script)

    def test_chain_after_loop(self):
        self.assertLess(self.text.index("done\n"),
                        self.text.index("chain_successor.sh"))


class ChainDecisionTests(unittest.TestCase):
    def test_mid_afternoon_chains_to_close(self):
        # Loop cap ends 20:21 UTC, close 23:30 UTC -> 189 minutes.
        now = CLOSE - 189 * 60
        self.assertEqual(chain_decision(now), 189)

    def test_at_close_no_chain(self):
        self.assertIsNone(chain_decision(CLOSE))

    def test_after_close_no_chain(self):
        self.assertIsNone(chain_decision(CLOSE + 3600))

    def test_twenty_minutes_left_no_chain(self):
        self.assertIsNone(chain_decision(CLOSE - 20 * 60))

    def test_twenty_one_minutes_left_chains(self):
        self.assertEqual(chain_decision(CLOSE - 21 * 60), 21)

    def test_early_end_capped_at_330(self):
        # Loop ends 8 hours before close -> cap at 330, and the
        # successor will chain again when it ends.
        now = CLOSE - 8 * 3600
        self.assertEqual(chain_decision(now), 330)


if __name__ == "__main__":
    unittest.main()
