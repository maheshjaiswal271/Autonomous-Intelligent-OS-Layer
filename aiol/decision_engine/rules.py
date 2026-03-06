"""
AIOL Decision Engine — Rule Evaluator
Loads policies.yaml and evaluates incoming AI events against rules.
Matches the rule, validates safety constraints, and produces an action.

Safety First:
  - Protected processes are NEVER killed or restarted
  - Manual override flag stops all autonomous actions
  - Every decision is logged to SQLite audit log
  - Rate limiting prevents runaway action loops
"""
import time
import yaml
import asyncio
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from loguru import logger

POLICIES_PATH = Path(__file__).parent.parent / "config" / "policies.yaml"

# Protected process names — AI will NEVER autonomously act on these
PROTECTED_PROCESSES = {
    "systemd", "init", "kernel", "kthreadd", "ksoftirqd", "kworker",
    "migration", "rcu_sched", "rcu_bh", "watchdog", "sshd", "ssh",
    "aiol-telemetry", "aiol-ai-engine", "aiol-decision-engine",
    "aiol-self-heal", "aiol-security", "aiol-update", "aiol-dashboard",
    "NetworkManager", "networking", "systemd-resolved", "systemd-networkd",
    "dbus", "udev", "systemd-udevd",
}


class RuleEngine:
    """
    Evaluates events against policy rules and produces decisions.
    """

    def __init__(self):
        self.rules: List[Dict] = []
        self.global_config: Dict = {}
        self._action_cooldowns: Dict[str, float] = {}  # "rule_id:target" → last_fired_ts
        self.load_policies()

    def load_policies(self):
        """Load or reload policies from YAML file."""
        with open(POLICIES_PATH, "r") as f:
            data = yaml.safe_load(f)
        self.global_config = data.get("global", {})
        self.rules = sorted(
            data.get("rules", []),
            key=lambda r: -r.get("priority", 0)   # Higher priority first
        )
        logger.info(f"Loaded {len(self.rules)} policy rules")

    def _is_protected(self, target: str) -> bool:
        """Check if target is in the protected set."""
        if not target:
            return False
        target_lower = target.lower()
        return any(p in target_lower for p in PROTECTED_PROCESSES)

    def _is_in_cooldown(self, rule_id: str, target: str) -> bool:
        key = f"{rule_id}:{target}"
        last_fired = self._action_cooldowns.get(key, 0)
        return time.time() - last_fired < (self._get_rule_cooldown(rule_id))

    def _get_rule_cooldown(self, rule_id: str) -> int:
        for rule in self.rules:
            if rule.get("id") == rule_id:
                return rule.get("cooldown", 30)
        return 30

    def _mark_fired(self, rule_id: str, target: str):
        self._action_cooldowns[f"{rule_id}:{target}"] = time.time()

    def evaluate(self, event: Dict) -> Optional[Dict]:
        """
        Evaluate an incoming event against all rules.

        Returns a decision dict if a rule matches, None otherwise.
        The decision may or may not be auto-executable (check 'auto' field).
        """
        trigger = event.get("trigger", "")
        target = event.get("target", "system")
        score = event.get("score", 0.0)
        snapshot = event.get("snapshot", {})

        # Safety: never act on protected processes
        if self._is_protected(target):
            logger.debug(f"Skipping protected target: {target}")
            return None

        # Global safe mode: no automatic actions
        if self.global_config.get("safe_mode", False):
            return {
                "rule_id": "safe_mode",
                "trigger": trigger,
                "target": target,
                "action": "alert_only",
                "params": {},
                "auto": False,
                "reason": "Global safe mode enabled",
                "score": score,
            }

        # Evaluate context for condition expressions
        eval_context = {
            "score": score,
            "target": target,
            "snapshot": snapshot,
            "event": event,
            "protected_processes": PROTECTED_PROCESSES,
        }

        for rule in self.rules:
            # Must match trigger
            if rule.get("trigger") != trigger:
                continue

            # Evaluate condition expression
            condition = rule.get("condition", "True")
            try:
                if not eval(condition, {"__builtins__": {}}, eval_context):
                    continue
            except Exception as e:
                logger.warning(f"Rule '{rule['id']}' condition eval error: {e}")
                continue

            # Check cooldown
            if self._is_in_cooldown(rule["id"], target):
                logger.debug(f"Rule '{rule['id']}' in cooldown for target '{target}'")
                continue

            # Rule matched!
            self._mark_fired(rule["id"], target)

            decision = {
                "rule_id":     rule["id"],
                "trigger":     trigger,
                "target":      target,
                "action":      rule["action"],
                "params":      rule.get("params", {}),
                "auto":        rule.get("auto", False),
                "description": rule.get("description", ""),
                "score":       score,
                "event":       event,
                "timestamp":   time.time(),
            }

            logger.info(
                f"Rule matched: [{rule['id']}] → action={rule['action']} "
                f"target={target} auto={rule.get('auto')} score={score:.3f}"
            )
            return decision

        return None  # No rule matched

    def list_rules(self) -> List[Dict]:
        return self.rules

    def get_global_config(self) -> Dict:
        return self.global_config
