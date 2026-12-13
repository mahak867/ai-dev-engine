"""Computer use: APEX works a web browser or the desktop while you watch.

* ``browser`` drives a real browser window (Edge or Chrome already on the laptop, or
  Playwright's Chromium) with a visible APEX cursor and a caption that says what it is doing.
* ``desktop`` moves the real mouse and keyboard, reading the screen with a vision model.
* ``agent`` is the loop: the Planner plans, the Executor picks each step, the SelfHealer
  recovers from errors and the Reviewer checks the result before APEX says it's done.
* ``safety`` asks you before anything that sends, pays, deletes or signs in, keeps a list of
  the sites and apps you let APEX use, and never types a password.
"""
