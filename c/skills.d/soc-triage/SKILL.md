---
name: soc-triage
description: Triage a SIEM, EDR or XDR alert: what happened, whether it is real, how bad, what to do next. Use for any alert, detection or suspicious log lines.
---

# Alert triage

1. **State the claim.** Which rule fired, on which host, user and time (UTC). Copy the values exactly.
2. **Collect.** Read the raw event before the rule's own description. Run `extract_iocs` on it; run `decode_text` on every encoded command. List the parent process, command line, hash, signer, destination and account.
3. **Build a timeline.** One line an event: time, host, actor, action, source line. At least an hour each side of the alert where the data allows it.
4. **Test both stories.** Write the most likely harmless explanation and the most likely malicious one. For each, name the evidence that would prove it wrong, then look for that evidence.
5. **Decide.**
   - True positive: malicious or not allowed, with the evidence.
   - Benign true positive: the rule was right, the activity is allowed. Say who can confirm it.
   - False positive: the rule matched something it should not. Say what to tune.
   - Undetermined: say exactly which data is missing.
6. **Severity.** Raise it for a privileged account, a server or domain controller, more than one host, credential access, or data leaving. Lower it only with evidence.

Never call an alert closed because a lookup returned nothing: no reputation is not good reputation.

## Answer
Verdict and confidence (high, medium, low) / Severity / What happened, in 3 sentences / Timeline / Evidence, with file and line / Indicators, defanged / ATT&CK techniques, each with its evidence / Next steps in order, containment first / What is not known.
