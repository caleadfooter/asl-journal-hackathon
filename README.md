# ASL Journal

Keep a journal in ASL. Sign to your webcam, get an English draft from Sign-Speak IRIS 5, correct it in your own words, and save it all on your own computer.

Each entry keeps three things separate, linked from one Markdown file:

1. the original signed video,
2. Sign-Speak's translation, machine-made and never changed, labelled with its model and time,
3. your journal entry in English, with a word-by-word record of what you changed.

Judges: see [JUDGES.md](JUDGES.md).

## Run it

You need Python 3.10 or newer, a current Chrome or Edge, and a Sign-Speak API key (`s8k_...`) from https://client.sign-speak.com. There is nothing else to install.

1. Set the key in the terminal you will use.

   Windows PowerShell (this prompt keeps it out of your command history):

   ```powershell
   $env:SIGN_SPEAK_API_KEY = [Net.NetworkCredential]::new('', (Read-Host 'Key' -AsSecureString)).Password
   ```

   macOS or Linux:

   ```sh
   read -rs SIGN_SPEAK_API_KEY && export SIGN_SPEAK_API_KEY
   ```

2. Check it. This is free and uploads nothing: `python signspeak.py check`
3. Start the app: `python server.py`
4. Open http://127.0.0.1:8765

Press **Record with webcam**, sign, stop, review, then **Use this video**. Read the notice beside the button, then press **Translate to English**. Pressing it is your agreement to send the video. This can take a few minutes; a timer and the current step show that it is working. The English goes into **My journal entry** as a machine draft, unless you have already written there. Correct it, then press **Save entry**. If you save it unedited, `entry.md` says so.

Sign-Speak's translation never changes. **Edit this translation** puts it in **My journal entry**, and asks first if other words are there. After saving, **What you changed** shows removed words struck through and added words underlined. The same record is in `entry.md` and in `changes.diff`, compared with the translation your journal entry started from. Spacing changes are not counted. **Upload a video** takes an MP4, MOV or WebM file instead.

On macOS and Linux the command may be `python3`.

To look around without a key, run `python server.py --stand-in`. Every translation is then made up and labelled that way, and nothing leaves your computer.

## Privacy

- Nothing is sent until you press **Translate to English**. Pressing it means that you and everyone in the video agree. Sign-Speak may keep the video and train on it permanently, and this cannot be undone. The app records the time you agreed. **Check translation** does not send the video again.
- The server listens on `127.0.0.1` only. The key stays in the server and goes only to `api.sign-speak.com`.
- Webcam recordings have no sound. An uploaded video that has sound is sent with it.
- Before upload, the app makes a temporary copy and blanks descriptive metadata in the MP4, MOV or WebM file, such as location, camera and date tags. If it cannot follow the file, or finds an extra data track (some phone and action camera videos have one), it refuses and sends nothing. It does not inspect the picture, the sound or data hidden inside them. Your original is not changed, so it may still contain your location.
- **Delete the copy at Sign-Speak** removes the uploaded file. Sign-Speak says the bytes are purged within 14 days.
- Entries are in `data/entries/`. **Delete entry** asks first, then moves the entry to `data/trash/`; **Undo** brings it back. To remove it for good, delete its folder in `data/trash/`. To bring it back later, move the folder back to `data/entries/`. If Sign-Speak still has a copy of the video, you can delete that at the same time.

## How it uses the Sign-Speak API

| Call | Why |
| - | - |
| `GET /v1/models` | Free key check |
| `POST /v1/files`, `GET /v1/files/{id}` | Upload once, wait until ready, reuse for every model |
| `POST /v1/sign/translations` | Start an IRIS 5 translation, with an `Idempotency-Key` so an unanswered request can be repeated |
| `GET /v1/sign/translations/{id}` | Poll to completion; save the exact reply |
| `DELETE /v1/files/{id}` | Remove the uploaded copy |

You can choose the model for each translation. The app shows this under the selector:

| Model | What Sign-Speak says |
| - | - |
| `iris.5.glimpse` | The fastest |
| `iris.5.glance` | A good balance of speed and accuracy. Selected by default in this app |
| `iris.5.view` | Slower than Glance, but more accurate on long video |
| `iris.5.gaze` | The slowest, but the most accurate on long video |

IDs are saved as soon as they arrive. After a crash, restart or timeout, open the entry and press Translate again with the same model; the app then normally checks the same job. If the upload is gone and no job ID was saved, it starts a new job, which may be charged. The app stops on payment and quota errors. It shows error codes, never server messages or your content.

## What is new

Everything in this repository was built during the submission period (December 16 to 31, 2026), including all the Sign-Speak work. The look borrows from an earlier design mockup by the same author; none of that mockup's program code is used.

## Files

- `server.py`: local web server and entry storage. `static/`: the interface.
- `signspeak.py`: API client and command line tool.
- `demo/`: a static page that replays one real, dated API result. It makes no API calls.
- `shrink_clip.ps1`, `build_demo.py`: prepare the demo clip and page.
- `tests/`: offline tests. Run `python -m unittest discover tests`.

## Limits

Machine translation makes mistakes, so check it against your video. Only ASL to English is supported. Very long videos were not tested; the app's limit is 500 MB.
