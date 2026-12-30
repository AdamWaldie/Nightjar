---
name: incident-response
description: Run a security incident: scope, contain, remove, recover, and keep the record. Use for a confirmed or likely compromise.
---

# Incident response

Order matters: people's safety, then evidence, then containment, then removal.

1. **Declare.** What is confirmed, what is suspected, since when, who leads. Open a log: UTC time, who, action, result.
2. **Scope.** Accounts, hosts, data and the way in. Search every indicator across all hosts, not only the first.
3. **Preserve** before you change anything: memory, then disk and logs that will roll over. Record a SHA-256 for each item (`file_facts`).
4. **Contain.** Isolate hosts, disable accounts, revoke sessions and tokens, block destinations. Say what each action breaks and whether it can be undone. Do it at once across the scope, so the attacker is not warned piece by piece.
5. **Remove.** Close the way in, take out persistence, rebuild rather than clean where admin rights were lost, and change credentials after the attacker is out.
6. **Recover.** Restore from a backup older than the first compromise; watch those hosts more closely for 30 days.
7. **Learn.** Root cause, what worked, what was slow, and one owner and date for each action.

Propose destructive or disruptive actions; do not run them without a person's yes. Legal, privacy and regulator deadlines belong to the incident lead: raise them early.

## Answer
Status in 3 lines a manager can read / Timeline / Scope table / Actions done / Actions next, with owner / Open questions.
