APEX on a USB stick
===================

Start it
  Windows  double-click  APEX.vbs   (no black window; or "Start APEX (Windows).bat")
  macOS    double-click  "Start APEX (Mac).command"
           (first time: right-click > Open if macOS asks)
  Linux    run           ./start-apex.sh

A window opens, the local models load (10 to 60 seconds from a USB stick), and
the APEX dashboard opens in your browser. APEX picks models for this laptop's
RAM: a main model for planning, code and review, and a fast one for docs. Leave the window open while you work;
close it or press Ctrl+C to stop.

Without a terminal (APEX.vbs)
  APEX.vbs starts everything with no console window and writes its messages to
  data\logs\launcher.log. Close the APEX panel, or Quit on the APEX icon by the
  clock, to stop it. Mac: "Start APEX quietly (Mac).command".
  Start with Windows: off unless you turn it on, in the panel's More menu or the
  tray icon. It adds one file, APEX.vbs, to your Startup folder; it starts APEX
  only when this stick is plugged in. Turning it off removes just that file.

Update to the latest APEX (with Wi-Fi)
  Windows  close APEX, then double-click  "Update APEX (Windows).bat"
  It downloads the newest APEX from GitHub and replaces only the app files.
  models/, data/ and keys.env stay exactly as they are. If it stops half way,
  the stick is left as it was.
  Mac/Linux: runtime/<this computer>/python/bin/python3 app/update.py --stick . --source <unpacked APEX>

Online or offline
  No setup needed for offline: the model in models/ runs on the laptop's CPU
  (or the GPU on Apple silicon). Nothing leaves the laptop.
  For faster, stronger answers when you have Wi-Fi, copy keys.env.example to
  keys.env and add a free Groq key. APEX then uses the cloud first and falls
  back to the local model if the network drops.
  Force offline even with keys:  add --offline after the launcher, e.g.
    ./start-apex.sh --offline

What is on the stick
  app/       the launcher script
  runtime/   Python, APEX and llama-server for each operating system
  models/    the local models (GGUF); models.json lists them
  data/      your runs, agent memory, generated projects, logs, and the
             folder list and search index (data/workspace)
  keys.env   your cloud keys, if you add them (readable by anyone with the stick)

Bigger models for this laptop (one time, with Wi-Fi)
  Windows  double-click  "Get models for this laptop (Windows).bat"
  others   app/launch.py --get-models auto   (with the stick's Python)
  8 GB laptop   Qwen3.5 4B
  16 GB laptop  Qwen3.5 9B + Gemma 4 E2B
  32 GB laptop  Gemma 4 26B A4B + Gemma 4 E4B

Let APEX read your files (read-only)
  Windows  double-click  "Let APEX read my files (Windows).bat"
  others   app/launch.py --apex folders home   then   app/launch.py --apex index
  System folders, AppData, keys, passwords, .env files, browser profiles and
  git-ignored files are always skipped. The list and the index stay in
  data/workspace on this stick. In your editor, the model apex/ask answers
  from these files.

Update APEX (keeps models, keys.env and data)
  Download APEX-update from the latest Portable (USB) run, delete the runtime
  and app folders here, then copy the update's contents onto the stick.
  Never copy a models folder over this one: its models.json lists what you have.

Useful options (add after the launcher name)
  --offline            never use the cloud
  --cache-on-laptop    copy the models to this laptop once; later starts are fast
  --main KEY           use another model as main, e.g. qwen3-coder-30b-a3b
  --no-fast            run one model only (saves RAM)
  --no-voice           don't start the offline speech model (Windows sticks carry whisper.cpp)
  --no-vision          skip the vision file (saves about 1 GB of RAM; pictures then need Wi-Fi)
  --connect            print settings for Continue, Cursor and Aider

Troubleshooting
  The model did not start      see data/logs/llama-server.log
  Slow answers offline         big models on a CPU are slow; try --main qwen3.5-9b
  "no runtime for <system>"    rebuild the stick with that platform included
  The stick must be exFAT, not FAT32: the big models are files over 4 GB.
