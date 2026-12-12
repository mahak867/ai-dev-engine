APEX on a USB stick
===================

Start it
  Windows  double-click  "Start APEX (Windows).bat"
  macOS    double-click  "Start APEX (Mac).command"
           (first time: right-click > Open if macOS asks)
  Linux    run           ./start-apex.sh

A window opens, the local model loads (10 to 60 seconds from a USB stick), and
the APEX dashboard opens in your browser. Leave the window open while you work;
close it or press Ctrl+C to stop.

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
  models/    the local model (GGUF)
  data/      your runs, agent memory, generated projects and logs
  keys.env   your cloud keys, if you add them (readable by anyone with the stick)

Troubleshooting
  The model did not start      see data/logs/llama-server.log
  Slow answers offline         small models on a CPU are slow; a 3B or 7B model
                               needs more RAM (8 GB / 16 GB)
  "no runtime for <system>"    rebuild the stick with that platform included
  Use exFAT, not FAT32, if you pick the 7B model or copy big projects.
