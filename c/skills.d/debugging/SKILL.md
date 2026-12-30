---
name: debugging
description: Find the cause of a bug, a crash, a failing test or a wrong result. Use when something does not work and the reason is not known.
---

# Debugging

1. **Reproduce** it with the smallest command, and keep the exact error. If you cannot reproduce it, say what you need.
2. **Read the whole error**, the first one especially: later ones are often its result.
3. **Narrow.** What changed last? Which input works and which does not? Cut the search in half each time.
4. **One guess at a time.** Write what you think is wrong and what you would see if it were true; then check with a print, a test or a value. Change one thing, and undo it if it did not help.
5. **Find the cause.** Keep asking why until fixing it would have prevented the bug, not only hidden it.
6. **Fix and prove.** The command that failed now works, a test covers it, and nothing near it broke.

After three wrong guesses, stop and check what you took for granted: the version, the path, the configuration, whether the code you are editing is the code that runs.

## Answer
Cause, with file:line / How it was shown / The fix / The proof / Anything still unexplained.
