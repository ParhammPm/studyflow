StudyFlow — portable version (no install)
=========================================

Run: double-click StudyFlow.exe in this folder.
Your data (programme, ticks, books) lives in %APPDATA%\KonkurApp and
is never inside this folder, so this folder can be moved or deleted
without losing your progress.

UPGRADING to a newer portable version — read first
-------------------------------------------------
Windows locks the running program, so extracting a new version OVER
the folder this copy runs from FAILS (locked exe/DLLs) or leaves
old files behind. Do this instead:

  1. Close StudyFlow completely (close the window; check that no
     StudyFlow server is still running — open http://localhost:8765
     in a browser: it must NOT answer).
  2. Extract the new ZIP into a FRESH folder, e.g.
     StudyFlow-1.11.97 for version 1.11.97 (a new folder per version
     keeps old files from ever mixing with new ones).
  3. Run StudyFlow.exe from the new folder and check it opens.
  4. Only then delete the old folder.

NEVER extract the ZIP over the folder a running StudyFlow.exe lives
in, and never run two copies (installed + portable, or two portable
folders) at the same time — they share port 8765 and the second one
refuses to start ("already running" / "port already in use").

If the app says an update is available inside the program: the
in-app updater does NOT work in the desktop build. Update only by
downloading the new portable ZIP or installer, as above.
