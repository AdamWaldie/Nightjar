---
name: phishing-analysis
description: Analyse a suspicious email: headers, sender authentication, links, attachments and the verdict. Use for .eml files, pasted headers or reported phishing.
---

# Phishing analysis

1. Run `parse_email` on the .eml. Never open a link or run an attachment.
2. **Sender.** Compare From, Reply-To, Return-Path and the display name. Look for a lookalike domain (swapped, added or accented letters).
3. **Authentication.** Read SPF, DKIM and DMARC from the topmost Authentication-Results, the one your own server wrote; lower ones can be forged. A pass proves which domain sent it, not that it is honest: compromised accounts pass.
4. **Path.** Read Received from the bottom up. Trust only the lines added by your own servers.
5. **Links.** Compare the text shown with the real address. Note redirectors, shorteners, IP addresses, QR codes, and the user's address inside the link.
6. **Attachments.** Run `file_facts` on each. Treat HTML, ISO, LNK, OneNote, macro documents and password-protected archives as high risk.
7. **Intent.** Credential theft, malware, payment fraud, callback, or plain spam.

## Answer
Verdict and confidence / Why, strongest evidence first / Sender and authentication table / Indicators, defanged / Who else to look for: same sender, subject, link or hash / Actions: remove from mailboxes, block, reset credentials and revoke sessions if anyone entered them.
