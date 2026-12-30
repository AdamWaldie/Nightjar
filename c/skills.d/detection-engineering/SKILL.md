---
name: detection-engineering
description: Write, review or tune detections in Sigma, KQL, SPL, EQL, Suricata or YARA. Use to turn a technique, an incident or a report into a rule, or to cut false positives.
---

# Detection engineering

1. **Behaviour first.** Describe what the attacker must do, not the tool's name or a hash. Map it to one ATT&CK technique.
2. **Check the data.** Name the log source and the exact fields. Do not invent a field or a table: when unsure, say so and ask for a sample event.
3. **Write the rule.** Filter on time and the most selective field first. Name the exclusions one by one with a reason; never exclude by a value the attacker controls, such as a file name alone.
4. **Test.** Give one event that must match and one similar harmless event that must not. If you have sample logs, run the logic on them with a command.
5. **Estimate noise.** How many hits a day, from what. If you cannot measure it, say it is not measured.
6. **Evasion.** Say in one line how it could be avoided, and what would still catch it.

KQL: filter `TimeGenerated` (Sentinel) or `Timestamp` (Defender XDR) first, prefer `has` to `contains`, and project only the columns needed. Sigma: set `logsource`, `falsepositives`, `level` and `tags`.

## Answer
The rule in a code block / What it detects and why it works / Data it needs / Known false positives / Test events / ATT&CK / Severity and what the analyst does first.
