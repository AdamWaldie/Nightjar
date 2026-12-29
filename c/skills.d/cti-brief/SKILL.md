---
name: cti-brief
description: Write a short threat intelligence brief for a customer or a SOC from reports, advisories or raw notes. Use for CVE advisories, campaign summaries and weekly briefs.
---

# Threat intelligence brief

1. **Reader.** An executive needs risk and decisions; a SOC needs detections and indicators. Write for one.
2. **Sources.** Say where each claim comes from and its date. Two articles that quote the same report are one source.
3. **Separate** what is reported, what you conclude, and what is unknown. Use likelihood words with care: likely, about even, unlikely; and give a confidence.
4. **CVE**: run `cve_lookup` for the score, EPSS and whether CISA lists it as exploited. Rank by exploitation and exposure before the CVSS score.
5. **So what.** Name who is affected, by product and version, and what to do this week.
6. Attribute to a group only when a source does, and name that source.

## Answer
Headline, one sentence / Why it matters to the reader / What happened / Who is affected / What to do, in order / Detections and indicators, defanged / Confidence and gaps / Sources with dates.
