## Proton script clock fix

Under Proton, scripted mod machines lose their hydraulics mid-work. The game log says:

    mod <id>: script <file> stopped, the machine goes on without it: its steps took more than 150 ms in a second

The game reads `GetThreadTimes` at every Luau loop iteration and function call to enforce that limit. Wine implements the call by parsing `/proc/<pid>/task/<tid>/stat`: about 6.5 us a call, in 10 ms steps, so the metering uses up the script's allowance. Stock machines run no mod scripts and are not affected.

`version.dll` points that one import at the performance counter (0.06 us a call). The game's limits still apply, in wall time. It does nothing on real Windows.

1. `./build.sh`
2. Copy `version.dll` beside `dirttown.exe`.
3. Steam launch options: `WINEDLLOVERRIDES="version=n,b" %command%`

To undo, clear the launch options and delete the DLL.
