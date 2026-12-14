# Set up APEX on your USB stick

This guide puts APEX on a USB stick and runs it on a Windows laptop. It was
written for a 128 GB SanDisk Ultra and a Lenovo Yoga with an 11th gen Core i7
and 32 GB of RAM, but works on any laptop.

You'll end up with a stick you can plug into any laptop: double-click, and
APEX opens in the browser. With Wi-Fi it uses Groq's cloud models; without
Wi-Fi it runs local models from the stick, and the laptop installs nothing.

## 1. Check the stick is exFAT

The big offline models are single files over 4 GB, which FAT32 can't hold.

1. Plug in the stick and open **File Explorer > This PC**.
2. Right-click the stick and choose **Properties**.
3. **File system** should say **exFAT**. A new 128 GB SanDisk Ultra usually
   does.

If it says FAT32, copy anything you need off it, then right-click the stick,
choose **Format**, pick **exFAT** and press **Start**. This erases the stick.

## 2. Download the APEX folder

1. Open the latest **Portable (USB)** run that built the full folder, on the
   repository's Actions page.
2. Under **Artifacts**, download **APEX-usb** (about 4 GB, a zip).
3. Unzip it and copy the **APEX** folder's contents onto the stick, for example
   to `E:\APEX`.

The folder has Python, APEX and llama.cpp for Windows, macOS and Linux, plus
Qwen3.5 4B, the model for 8 GB laptops, so it already works offline anywhere.

To build the folder yourself instead (needs Python 3.10+ and internet):

```
python portable\prepare.py --dest E:\APEX --tier 32gb
```

## 3. Add your Groq key (for online mode)

1. Get a free key at console.groq.com/keys.
2. On the stick, copy `keys.env.example` and name the copy `keys.env`.
3. Open `keys.env` in Notepad and paste the key after `GROQ_API_KEY=`, with no
   spaces or quotes:

   ```
   GROQ_API_KEY=gsk_your_key_here
   ```

4. Save.

Have a second Groq key? Add it on the next line as `GROQ_API_KEY_2=...`. APEX
uses both and moves to the other one when Groq rate-limits the first.
Both keys usually belong to one Groq account, and Groq's free tier limits the
account, not the key (8,000 tokens a minute and 200,000 a day for gpt-oss-120b).
APEX keeps each request inside that minute's allowance and waits when it's used up.

`keys.env` stays on the stick and is never part of the repository. Anyone who
has the stick can read it, so revoke the key at console.groq.com if you lose
the stick.

## 4. Put the best offline models on the stick (one time)

On the Yoga, with Wi-Fi, double-click **Get models for this laptop
(Windows).bat** on the stick. It reads the laptop's RAM and downloads the
models for it. For 32 GB that's Gemma 4 26B A4B and Gemma 4 E4B, about 22 GB,
which takes a while.

To fill the stick for every kind of laptop (8, 16 and 32 GB, about 33 GB),
run it from a terminal in the stick's folder:

```
"Get models for this laptop (Windows).bat" all
```

Use `all+extras` to add Qwen3 Coder 30B and Phi-4 mini too (about 55 GB).

## 5. Start APEX

Double-click **Start APEX (Windows).bat** on the stick. Or double-click **APEX.vbs** for the same start with no black console window (see the README).

- A window opens and loads the models. From a stick the big model takes about
  a minute; add `--cache-on-laptop` once to copy it to the laptop so later
  starts take seconds.
- The APEX dashboard opens in the browser at http://localhost:8000.
- Leave the window open while you work. Close it to stop APEX.

The window says which models it loaded, whether it's online or offline, and
how many CPU threads it uses. Force offline with Wi-Fi on:

```
"Start APEX (Windows).bat" --offline
```

If Windows SmartScreen warns about the file, choose **More info > Run anyway**.

To have the Executor run and test what APEX writes (no Docker needed), start it
with `--run-tests`:

```
"Start APEX (Windows).bat" --run-tests
```

It runs generated projects on the laptop itself, in a temporary folder with no
keys and a time limit, so only use it for code you would run anyway.

## 6. Let APEX read your files

Double-click **Let APEX read my files (Windows).bat**. Answer **Y** to let it
read your whole user folder, or **N** and paste one folder, such as your code
folder. It then builds a search index; the first time can take a few minutes
for a big home folder, and later runs only read what changed.

APEX only reads these files, never changes them, and always skips Windows and
app folders, AppData, passwords, keys, `.env` files, browser profiles and
anything your `.gitignore` excludes. The list and the index are saved on the
stick, in `data\workspace`.

Then, in the dashboard or your editor, ask things like "where do I handle
login errors?" and the answer points to the file and line. Run the same file
again to add a folder or refresh the index.

To see how fast the models on the stick are on this laptop, run this in
the stick's folder (it starts the local model, times it and prints a table):

```
"Start APEX (Windows).bat" --speed --offline
```

## 7. Use it from your editor

While APEX is running it is also an AI your editor can use, at
`http://localhost:8000/v1` with model `apex/code`. In a terminal in the
stick's folder:

```
"Start APEX (Windows).bat" --connect
```

prints ready-made settings for Continue, Cursor, Aider and any OpenAI-style
tool. The same setting keeps working when the Wi-Fi drops, on the local
models. Pick the model `apex/ask` in the editor's chat to have answers drawn
from your indexed folders.

## Which model answers

| Laptop RAM | Main model (planning, code, review) | Fast model (docs, notes) |
|---|---|---|
| 8 GB | Qwen3.5 4B | Qwen3.5 4B |
| 16 GB | Qwen3.5 9B | Gemma 4 E2B |
| 32 GB | Gemma 4 26B A4B | Gemma 4 E4B |
| Online | Groq: gpt-oss-120b for planning and review, gpt-oss-120b and MiniMax M2.7 for code | Llama 3.1 8B |

More detail, and why these models, in [docs/MODELS.md](docs/MODELS.md).

## For the repository's benchmark (optional)

The **Benchmark** workflow scores APEX on 30 coding tasks with Groq. It needs
the key as a repository secret on this repository: **Settings > Secrets and
variables > Actions > New repository secret**, name `GROQ_API_KEY`,
`GROQ_API_KEY_1` or `GROQ_API_KEY_2`, value your key. Save two keys under two of
those names and the run switches keys when one is rate-limited. Then run **Actions > Benchmark > Run
workflow**.

## Update APEX later (keeps your models, keys and files)

New APEX features come as a smaller download with no models in it, so the
models you already put on the stick, your `keys.env` and everything in `data`
(memory, allowed folders, projects) stay as they are.

1. Close the APEX window if it's open.
2. Open the latest **Portable (USB)** run on the Actions page and download
   **APEX-update** (or **APEX-usb** if that's the only one; see the note below).
3. On the stick, delete only the **runtime** and **app** folders. Leave
   `models`, `data` and `keys.env` alone.
4. Unzip the download and copy everything in it onto the stick, choosing
   **Replace the files in the destination** when Windows asks.
5. Start APEX as usual.

If you only have **APEX-usb**, do the same but don't copy its `models` folder:
it holds only the 8 GB model, and its `models.json` would hide the bigger models
you downloaded.

## If something goes wrong

| What you see | What to do |
|---|---|
| "could not save ... reformat it as exFAT" | The stick is FAT32; see step 1 |
| "The local model did not start" | Open `data\logs\llama-server.log` on the stick |
| Answers are slow offline | Normal for big models on a CPU; use `--main qwen3.5-9b` for quicker drafts |
| "No model available" | Run step 4, or add a Groq key in step 3 |
| The dashboard didn't open | Go to http://localhost:8000 yourself |
