# ASL Journal: guide for judges

A journal you keep in ASL. Sign an entry to your webcam, correct the English draft from IRIS 5, and keep the video and your words together on your own computer.

Demo video: https://youtu.be/BN67f7wgH6U

## Look without installing

https://caleadfooter.github.io/asl-journal-hackathon/ replays one saved IRIS 5 result. Press **Replay the translation**, click a line to jump to that moment, then edit the text to see what changed.

## Run it

You need Python 3.10 or newer, Chrome or Edge, and your Sign-Speak API key. There is nothing else to install.

```
git clone https://github.com/caleadfooter/asl-journal-hackathon.git
cd asl-journal-hackathon
```

Set your key in the same terminal.

Windows PowerShell:

```powershell
$env:SIGN_SPEAK_API_KEY = [Net.NetworkCredential]::new('', (Read-Host 'Key' -AsSecureString)).Password
```

macOS or Linux:

```sh
read -rs SIGN_SPEAK_API_KEY && export SIGN_SPEAK_API_KEY
```

Then start the app and open http://127.0.0.1:8765

```
python server.py
```

## Try it

1. **New entry**, **Record with webcam**, sign, **Stop recording**, **Use this video**.
2. **Translate to English**.
3. Click a line of the translation to jump to that moment in your video.
4. Correct the text in **My journal entry** and press **Save entry**. **What you changed** shows your edits.

## Also in the journal

- Written entries, with a video added later if wanted
- Search, calendar, tags and date changes
- Automatic saving
- Deleted entries, with restore and empty trash
- Export or print, as text only or complete data
- An optional password lock. It locks the app, not the files.

## Tested

On Windows 11 with Python 3.12 and Chromium-based browsers, with offline tests (`python -m unittest discover tests`). Not tested on macOS, Linux, Firefox or Safari.
