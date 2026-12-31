# ASL Journal

Keep a journal in ASL. Sign to your webcam, get an English draft from Sign-Speak IRIS 5, correct it in your own words, and save it all on your own computer.

Each entry keeps three things separate, linked from one Markdown file:

1. the original signed video,
2. Sign-Speak's translation, never changed, labelled with its model and time,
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

Press **New entry**, then **Record with webcam**, sign, stop, review, then **Use this video**. Read the notice beside the button, then press **Translate to English**. Pressing it is your agreement to send the video. This can take a few minutes; a timer and the current step show that it is working. The English goes into **My journal entry** as a draft, unless you have already written there. Correct it; your changes save by themselves about a second after you stop typing. Press **Save entry** to save at once, or to keep the draft unedited; `entry.md` then says "Sign-Speak draft, not edited".

Sign-Speak's translation never changes. **Edit this translation** puts it in **My journal entry**, and asks first if other words are there. Once saved, **What you changed** shows removed words struck through and added words underlined. The same record is in `entry.md` and in `changes.diff`, compared with the translation your journal entry started from. Spacing changes are not counted. **Upload a video** takes an MP4, MOV or WebM file instead.

**Write an entry** starts an entry with a title and text only. It has no video or translation, and nothing is sent to Sign-Speak. Later you can press **Add a video** in it to record or upload one. The date, title and text stay as they are, and you can then translate the video as usual. A video cannot be replaced once it is added.

**Change date**, at the top of an entry, sets the date and time it is listed and found under. The time it was created is kept, and its folder keeps its name.

**Calendar** shows a month and the entries of each day. **Tags** group entries: add or remove them inside an entry, and choose one under **Tags** to see only its entries. Tags are also in `entry.md` and in exports.

**Search** looks through titles, journal text, Sign-Speak's translations, tags and dates, on your computer only. An entry matches when it has every word you type.

**Export or print**, for one entry or all of them:

- **Text only** is one text file with dates, titles and journal text.
- **Complete data** is a ZIP file with the videos, journal text, Sign-Speak's translations and your changes. The app blanks location, camera and date tags in the video copies where it can, and names any it could not clean before you download. It can be very large, so the app first shows the estimated size and the number of videos, and builds nothing until you press **Continue**.
- **Print the text** uses a plain layout.

An export never holds your key, API records, settings or deleted entries.

**If a save fails**, the app says so beside **Save entry**, keeps your words in the browser, and saves them when the server is back. If the entry was changed in another window, nothing is replaced until you choose what to keep.

On macOS and Linux the command may be `python3`.

To look around without a key, run `python server.py --stand-in`. Every translation is then made up and labelled that way, and nothing leaves your computer.

## Privacy

- Nothing is sent until you press **Translate to English**. Pressing it means that you and everyone in the video agree. Sign-Speak may keep the video and train on it permanently, and this cannot be undone. The app records the time you agreed. **Check translation** does not send the video again.
- The server listens on `127.0.0.1` only. The key stays in the server and goes only to `api.sign-speak.com`.
- Webcam recordings have no sound. An uploaded video that has sound is sent with it.
- Before upload, the app makes a temporary copy and blanks descriptive metadata in the MP4, MOV or WebM file, such as location, camera and date tags. If it cannot follow the file, or finds an extra data track (some phone and action camera videos have one), it refuses and sends nothing. It does not inspect the picture, the sound or data hidden inside them. Your original is not changed, so it may still contain your location.
- Words that are not saved yet are also kept in this browser's storage, and removed from it once they are saved.
- Entries are in `data/entries/`. **Delete entry** asks first, then moves the entry to `data/trash/`; **Undo**, or **Restore** in **Deleted entries**, brings it back. **Empty trash** removes deleted entries for good, after asking. You can also have them removed automatically 7, 30 or 90 days after you deleted them; this is off at first, runs when the app starts and when you open **Deleted entries**, and never contacts Sign-Speak. An entry with a copy recorded at Sign-Speak is not removed automatically. If Sign-Speak still has a copy of the video, **Delete here and at Sign-Speak** deletes that too; bringing the entry back does not bring that copy back. Sign-Speak says the bytes are purged within 14 days.

## Password lock

Off until you set a password in **Settings**. The server then refuses every entry, video, export and deleted entry until you unlock it. It locks when you press **Lock now** and when the app restarts. After three wrong passwords you have to wait before each new try.

**It locks the app only.** The files in the data folder are not encrypted. Anyone who can use this computer can still open them there. Words that are not saved yet are also kept in this browser.

Only a salted scrypt hash of the password is saved, in `data/lock.json`. The password itself is never saved or logged.

**Forgotten password:** stop the app, delete `data/lock.json` (`data/stand-in/lock.json` in stand-in mode), and start the app again. Your entries stay.

## How it uses the Sign-Speak API

| Call | Why |
| - | - |
| `GET /v1/models` | Free key check |
| `POST /v1/files`, `GET /v1/files/{id}` | Upload once, wait until ready, reuse for every model |
| `POST /v1/sign/translations` | Start an IRIS 5 translation, with an `Idempotency-Key` so an unanswered request can be repeated |
| `GET /v1/sign/translations/{id}` | Poll to completion; save the exact reply |
| `DELETE /v1/files/{id}` | Remove the uploaded copy |

You can choose the model for each translation, and run the same model again. Each run is a new translation, uses credit, and is kept with its model and time; earlier ones are never replaced. The app shows this under the selector:

| Model | What Sign-Speak says |
| - | - |
| `iris.5.glimpse` | The fastest |
| `iris.5.glance` | A good balance of speed and accuracy. Selected by default in this app |
| `iris.5.view` | Slower than Glance, but more accurate on long video |
| `iris.5.gaze` | The slowest, but the most accurate on long video |

IDs are saved as soon as they arrive. After a crash, restart or timeout, open the entry, keep the same model and press **Check translation**, which checks the same job. If the upload is gone and no job ID was saved, it starts a new job, which may be charged. The app stops on payment and quota errors. It shows error codes, never server messages or your content.

## What is new

Everything in this repository was built during the submission period (December 16 to 31, 2026), including all the Sign-Speak work. The look borrows from an earlier design mockup by the same author; none of that mockup's program code is used.

## Files

- `server.py`: local web server and entry storage. `static/`: the interface.
- `signspeak.py`: API client and command line tool.
- `demo/`: a static page that replays one real, dated API result. It makes no API calls.
- `shrink_clip.ps1`, `build_demo.py`: prepare the demo clip and page.
- `tests/`: offline tests. Run `python -m unittest discover tests`.

## Limits

Sign-Speak's translation can be wrong, so check it against your video. Only ASL to English is supported. Very long videos were not tested; the app's limit is 500 MB.
