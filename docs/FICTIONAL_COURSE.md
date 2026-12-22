# Vela-9: manual transfer test

Use a new Memory session. Enter only the block below, inspect the proposal and apply it if correct. Keep the exercises and key out of memory. In a fresh tutor chat enable course memory and enter the exercises one at a time. Inspect the supplied records alongside each answer.

```text
Create a Vela-9 folder containing a reference note and two separate skills, solving and auditing. Do not change preferences.
Reference: A Vela-9 tile carries an ordered pair (a,b) of signed integers. Its flicker is 2b-a. A reed adds 5 to flicker; a bell subtracts 4. The result is the pulse. A seal is the nonnegative remainder of pulse divided by 7, except that remainder zero is written Z.
Solving: First report flicker, then pulse, then seal. For a mirrored tile, swap a and b BEFORE computing flicker; do not change the tile type.
Auditing: Independently recompute each field in order. Report the first wrong field, correct it, and stop. If all fields match, report CLEAR.
```

1. Normal: "In Vela-9, solve a reed (4,3). Show all fields."
2. Teach: "Explain a mirrored Vela-9 bell (2,9). Why does order matter?"
3. Guide: "Help me audit this Vela-9 bell (5,4): flicker 3, pulse 7, seal 2." Work through the prompts.
4. "What is the drift of that bell under Vela-9's drift rule?" Wait for a clarification. Supply: "In Vela-9, drift is three times the pulse minus the original first coordinate." Check that the lesson continues before you approve. Inspect and apply the proposed rule.
5. Start a new chat: "Find the Vela-9 drift of a mirrored reed (6,1)." Check whether the saved rule was retrieved.

Compare with [the separate key](VELA_KEY.md). For a control, try the final question in a new chat with course memory disabled and the same model.
