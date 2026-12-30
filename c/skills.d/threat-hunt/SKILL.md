---
name: threat-hunt
description: Plan and run a threat hunt from a hypothesis, a technique or a report, and turn what it finds into detections. Use when there is no alert to start from.
---

# Threat hunt

1. **Hypothesis.** One sentence that can be proved wrong: "An attacker using <technique> would leave <evidence> in <data source>".
2. **Data.** Name the tables or logs, the fields and the retention. If the data is not collected, stop and report the gap: that is a finding.
3. **Query wide, then narrow.** Start with counts and rare values (parent and child process, first seen, few hosts), then look at single events. Keep every query you ran.
4. **Baseline.** Say what normal looks like here before calling anything odd. Rare is not the same as malicious.
5. **Pivot** from each suspicious event on host, user, hash, address and time.
6. **Close.** Every lead ends as malicious, benign with the reason, or open with an owner.

An empty result only counts if the query was shown to work: test it on an event you know exists.

## Answer
Hypothesis / Scope: data, time range, hosts / Queries, with what each is for / Findings with evidence / Gaps in visibility / Detections to build, and the next hunt.
