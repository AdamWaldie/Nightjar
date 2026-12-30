---
name: skill-creator
description: Create a new skill, or improve one that exists, and test it before it is relied on. Use when the user wants to teach a repeatable task, a house style or a playbook, or says a skill does not work well.
---

# Skill creator

A skill is a short set of expert instructions a model reads when a task needs them. Work through these steps with the user, one at a time. Ask at most two questions in a message.

1. **Understand.** What should the skill make possible? What does a user type when it is needed? What does a good result look like? Is there an example, a template or a past mistake to learn from? Take what the conversation already says before you ask.
2. **Draft.** Write the skill:
   - name: lower case words joined by hyphens
   - description: what it does **and** when to use it, with words a user would type. It is all a model sees when it chooses, so make it specific.
   - instructions: under 150 lines. Say what to do, in order, and why where it is not obvious. Give the shape of the answer and one short example. Leave out what any model knows already.
3. **Save** it with save_skill. The user sees the whole text and says yes.
4. **Test.** Agree on two or three realistic requests, one of them hard. For each, start two threads with the same request: one told "First call use_skill with name X and follow it", one told nothing about the skill. Do not tell either what you expect.
5. **Compare** when the results are in. For each request say which answer is better and why. Look for a step that was skipped, an instruction read in a way you did not mean, and text that changed nothing.
6. **Improve.** Fix the cause in general, not for that one example. Remove what did not help. Save again and repeat the tests until the user is satisfied or the skill no longer improves.
7. **Check the description.** Write three requests that should use the skill and three close ones that should not. If the description does not separate them, change it.

Never put passwords, keys, customer names or live indicators in a skill. If the skill makes no difference in the tests, say so: it may not be needed.

## Answer at the end
The skill's name, what it does, what the tests showed, and how to use it: type `/` and its name, or ask for the task.
