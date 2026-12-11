# AetherWorks Studio: your first verified change

This guide walks you through one small task, start to finish. You do not need to know Git,
programming or the Studio beforehand. Everything runs on this computer; you do not need the
internet.

**The task:** make your own copy of a small web page called **Review panel**, change its main
heading, save the change, look at it, and run the Studio's check until it says **pass**.

Most people finish in about 10 minutes. Take your time and read each step once before you do it.

## Words you will see

| Word | What it means here |
|---|---|
| **Starter** | The original page you copy from. You cannot change it. |
| **Copy** | Your own version of the starter. Only you work on it. |
| **Revision** | A saved version of your copy. Each save gets a new code made of 40 letters and digits (a "commit SHA"). You only ever need the first few characters. |
| **IDE** | The code editor inside the Studio (it looks like VS Code). |
| **Preview** | A view of the page exactly as it was at a saved revision. |
| **Check** | An automatic test of a saved revision. It says **pass** or **fail**, and why. |

## Before you start

Your facilitator has already started the Studio and will give you two passwords on paper:
one for the **Studio** and one for the **IDE**. You do not need any other account.

## Step 1: Sign in

1. Open the browser and go to `http://127.0.0.1:8787`.
2. Type the **Studio** password and press Enter.
3. You see the Studio. The bar at the top has three views: **Focus**, **Agent + Code** and
   **Catalog**.

## Step 2: Make your copy

1. Choose **Catalog** in the top bar.
2. Choose the **Starters** filter. You see a card called **Review panel**.
3. On that card choose **Extend**. A small form opens.
4. Fill it in:
   - **Name:** anything you like, for example `My panel`.
   - **Brief:** `change the review heading`
   - **Criterion:** `the copy shows the new title; the starter does not`
5. Choose **Create copy**.

The top of the page now shows your copy: its name, the starter it came from, the current
revision code, your brief and your criterion. A suggested-prompt banner may appear; you can
choose **Dismiss**. Your brief and criterion stay.

## Step 3: Change the heading in the IDE

1. Choose **Agent + Code** in the top bar. The IDE appears on the right.
2. If the IDE asks for a password, type the **IDE** password and press Enter.
3. If it asks **"Do you trust the authors of the files in this folder?"**, choose
   **Yes, I trust the authors**. These are the files of your own copy.
4. Open the page file: press **Ctrl+P**, type `index.html` and press Enter.
5. Near the top of the file, find the line that starts with `<h1`. It looks similar to:

   ```html
   <h1 id="...">Review panel</h1>
   ```

6. Change only the words **between** `>` and `</h1>`. For example:

   ```html
   <h1 id="...">Team review queue</h1>
   ```

   Do not change anything else on the line, and do not delete the heading.
7. Press **Ctrl+S** to save the file.

The Studio now shows **unsaved changes**. That is expected: the file is saved in the IDE, but it
is not yet a revision of your copy.

## Step 4: Save a revision

1. Choose **Save revision** (above the IDE).
2. After a moment the message area shows a new revision code, and the revision at the top of the
   page changes to that code. The "unsaved changes" note disappears.

## Step 5: Look at the preview

1. Choose **Preview**.
2. The preview shows your page at the revision you just saved. Your new heading is there.

The preview never shows unsaved work. If you change the file again, save a new revision before
you look.

## Step 6: Run the check

1. In the **Checks** panel choose **Check presentation**.
2. Wait a few seconds. The result appears in the list.

If it says **pass**, you are done. Well done.

If it says **fail**, the reason tells you what to fix:

| Reason | What it means | What to do |
|---|---|---|
| `heading_unchanged` | The heading still has the starter's words. | Go back to Step 3 and change the words, then save a new revision (Step 4) and check again. |
| `heading_missing` | The heading line is gone or broken. | Go back to Step 3, put the `<h1 id="...">` line back with your words, save a new revision and check again. |
| `starter_changed` | The original starter changed after you copied it. | You cannot fix this yourself. Tell the facilitator. |

Older results stay in the list marked **historical**. Only the result for your newest revision
counts.

## If something looks wrong

| You see | What it means | What to do |
|---|---|---|
| "Your copy changed since you started" (with a revision code) | Someone or something saved a newer revision first. Nothing was lost or overwritten. | Note the revision code shown, then choose **Save revision** again. |
| "These files cannot be saved" with a list | The copy contains files the Studio does not accept (for example extra files or links). | Undo the change named in the list in the IDE, then save again. |
| A part of the Studio says it is unavailable | One service is stopped. The message names a fix. | Tell the facilitator; the other parts keep working. |
| You are signed out | The Studio session ended. | Sign in again (Step 1). Your copy and revisions are kept. |

## Keyboard only

Everything above works without a mouse: **Tab** moves forward, **Shift+Tab** moves back,
**Enter** activates the focused button, and **Escape** closes a dialog. To leave the IDE and
return to the Studio buttons, press **Escape** and then **Shift+Tab** (or **Ctrl+F6**).

## For the facilitator

Start the Studio and print the passwords from the repository root:

```powershell
docker compose -f ux-workspace/studio/compose.yaml up -d --pull never --no-build
python ux-workspace/studio/scripts/show_login.py
```

The usability protocol and the result sheet are in
`docs/Playground/evidence/slice-b/usability.md`.
