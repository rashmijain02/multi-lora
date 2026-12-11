# SC-202 usability protocol and result sheet (slice B)

**Feature:** `specs/002-aetherworks-studio` | **Task:** T-B38 | **Status:** protocol ready;
**not run**. The owner runs it and fills in the sheet below. Nothing here is automated, and no
agent may fill in results.

**Success criterion SC-202:** at least **4 of 5** first-time participants finish the task within
**15 minutes** without facilitator help, offline, using only
[`docs/Playground/LEARNER-GUIDE.md`](../../LEARNER-GUIDE.md).

## Task given to each participant

Copy the starter `review-panel`, change its heading in the IDE, save a revision, preview it, and
run the presentation check until it shows `pass`.

Read this aloud, word for word: *"Please follow the printed guide to make your own copy of the
Review panel page, change its heading, save, preview it and run the check until it passes. I
cannot help you during the task. Tell me when you are done or if you want to stop."*

## Participants

- Five people who have **never** used the Studio, code-server or Forgejo for this project.
  Prior general computer use is fine; prior Git or programming knowledge is neither required nor
  excluded (record it, below).
- Record each participant only as `P1`–`P5`. Do not record names, emails, employers, photos,
  screen recordings or voice. Prior-experience answers are coarse (`none` / `some` / `daily`).

## Preparation (owner, once, online)

From the repository root, on the host that will be used for every session:

```powershell
python ux-workspace/studio/scripts/prepare.py --slice b
python ux-workspace/studio/scripts/preflight.py
```

`preflight.py` must report slice B ready. Print `docs/Playground/LEARNER-GUIDE.md`.

## Before each participant (owner)

1. **Disconnect the network** (unplug the cable or turn off Wi-Fi) and keep it off for the
   session. Record that you did.
2. Start from a fresh Studio so no earlier copy or result is visible. This **deletes all Studio
   state on this host** (every copy, revision, run and check):

   ```powershell
   docker compose -f ux-workspace/studio/compose.yaml down -v
   docker compose -f ux-workspace/studio/compose.yaml up -d --pull never --no-build
   python ux-workspace/studio/scripts/show_login.py
   ```

3. Write the Studio and IDE passwords on a slip of paper for the participant.
4. Open a fresh browser window (private window, zoom 100%) at `http://127.0.0.1:8787`, signed
   out. Close every other tab.
5. Put the printed guide next to the keyboard.

## During the session

- **Timer start:** when the participant first opens the **Catalog** view (Step 2 of the guide).
  Signing in is not timed.
- **Timer stop:** when the Checks panel shows `pass` for the participant's newest revision.
- **No help.** You may repeat the task sentence. Any other help (pointing, explaining, typing)
  ends the attempt as **not successful**; note what was asked and when.
- The participant may stop at any time; that is recorded as not successful.
- **Hard limit:** stop at 20:00 so time over 15:00 is still measured.
- Watch silently and note **blockers**: anything that stopped progress for more than about 30
  seconds, with the guide step number and what was on screen.

## After the session

1. Read the result from the Studio (do not rely on memory): the check status and the revision
   code (first 7 characters).
2. Ask two questions and record the answers in a few words:
   - "What was the hardest part?"
   - "Was anything in the guide unclear?"
3. Fill in one row below. Then go to "Before each participant" for the next person.

## Success rule per participant

**Success** = the presentation check shows `pass` for the newest revision of the participant's
own copy, within **15:00**, with **no** facilitator help.

## Result sheet

**Environment**

| Field | Value |
|---|---|
| Date(s) | |
| Facilitator | (owner initials only) |
| Host OS and Docker engine | |
| Studio `release_id` (from Readiness) | |
| Network disconnected for every session (yes/no) | |
| Browser and version | |
| Screen width (px) and zoom | |

**Participants**

| ID | Prior experience (Git / code editors: none, some, daily) | Time to `pass` (mm:ss) | Success (yes/no) | Help given (what, when) | Blockers (guide step: what happened) | Hardest part (their words) | Guide unclear? |
|---|---|---|---|---|---|---|---|
| P1 | | | | | | | |
| P2 | | | | | | | |
| P3 | | | | | | | |
| P4 | | | | | | | |
| P5 | | | | | | | |

**Gate**

| Item | Value |
|---|---|
| Successful participants | __ / 5 |
| SC-202 (≥ 4/5 within 15 min, no help) | pass / fail |
| Median time of successful participants | |
| Guide or product changes suggested by the blockers | |
| Owner sign-off (initials, date) | |
