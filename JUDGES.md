# Guide for judges

## 1. What it does

You sign a journal entry in ASL to your webcam.
Sign-Speak IRIS 5 turns it into an English draft, and you correct it.
Your video, Sign-Speak's translation, your journal entry and what you changed are saved on your computer.

## 2. Try it with no key (1 minute)

1. Open https://caleadfooter.github.io/asl-journal-hackathon/
2. Play the video.
3. Press **Replay the translation**. The English lines appear, and **My journal entry** fills in.
4. Click a line to jump to that moment in the video.
5. Edit the text. **What you changed** shows removed words struck through and added words underlined, and the saved journal entry changes as you type.

This page replays one real, saved IRIS 5 result. It sends nothing and saves nothing.

## 3. Run it live with your own key

You need:

- Python 3.10 or newer. There is nothing else to install.
- Chrome or Edge.
- A webcam, or a short ASL video (MP4, MOV or WebM).
- A Sign-Speak API key that starts with `s8k_`, from https://client.sign-speak.com.

Steps:

1. **Download.** With git:

   ```
   git clone https://github.com/caleadfooter/asl-journal-hackathon.git
   cd asl-journal-hackathon
   ```

   Or on the GitHub page, press **Code**, then **Download ZIP**. Unzip it and open a terminal in that folder.

2. **Set your key** in that terminal. It is not shown as you paste it. Press Enter after pasting.

   Windows PowerShell:

   ```powershell
   $env:SIGN_SPEAK_API_KEY = [Net.NetworkCredential]::new('', (Read-Host 'Key' -AsSecureString)).Password
   ```

   macOS or Linux:

   ```sh
   read -rs SIGN_SPEAK_API_KEY && export SIGN_SPEAK_API_KEY
   ```

3. **Check the key.** This is free and uploads nothing. On macOS or Linux, use `python3` if `python` is not found.

   ```
   python signspeak.py check
   ```

4. **Start the app** in the same terminal, and leave it open:

   ```
   python server.py
   ```

5. Open http://127.0.0.1:8765
6. Press **New entry**, then **Record with webcam**, and allow the camera. Press **Start recording**, sign, then press **Stop recording**. Or press **Upload a video** and choose a file.
7. Watch it, then press **Use this video**. **Record again** starts over.
8. Read the notice beside the button, then press **Translate to English**. Pressing it is your agreement to send the video.
9. Correct the English under **Write or edit your journal entry here**, and add a title. Your changes save by themselves; the time appears beside **Save entry**. Press **Save entry** to save at once, or to keep the draft unedited. Sign-Speak's translation cannot be edited; its **Edit this translation** button takes you to **My journal entry**.

**Which model?** Keep `iris.5.glance`, or choose another before step 8. A line under the selector describes your choice:

| Model | What Sign-Speak says |
| - | - |
| `iris.5.glimpse` | The fastest |
| `iris.5.glance` | A good balance of speed and accuracy. Selected by default in this app |
| `iris.5.view` | Slower than Glance, but more accurate on long video |
| `iris.5.gaze` | The slowest, but the most accurate on long video |

Our clips were short (32 and 40 seconds), so we did not test the long-video claims.

**More to try:**

- **Write an entry**, on the New entry screen, starts an entry with no video. Nothing is sent to Sign-Speak. **Add a video**, in that entry, adds one later and keeps your text.
- **Change date**, at the top of an entry, moves it to another day.
- **Search**, above your entries, finds words in titles, journal text and translations, and dates such as "Dec 30".
- **Calendar** shows your entries by month. Choose a day to see its entries.
- **Tags**: add them inside an entry, then choose one under **Tags** to see only those entries.
- **Export or print** gives you the text only, or complete data with the videos. It can also print the text.
- **Settings** has an optional password lock, off by default. It locks the app only: the files on the computer are not encrypted.
- **Deleted entries**, in the menu, shows what you deleted. **Restore** brings an entry back. **Empty trash** removes them for good, after asking. Automatic removal after 7, 30 or 90 days is off until you choose it.

To delete an entry, open it and press **Delete entry** under your journal text. The app asks first and moves the entry to `data/trash/`. **Undo** brings it back.

To stop the app, press Ctrl+C in the terminal.

**No key?** Skip steps 2 and 3, and start with `python server.py --stand-in`. Every screen works, but the translations are made up and labelled STAND-IN. Nothing is sent.

## 4. What you should see

| Step | On screen |
| - | - |
| Check the key | `Key accepted. IRIS 5 models: iris.5.glimpse, iris.5.glance, iris.5.view, iris.5.gaze` |
| Start the app | `ASL Journal (live): http://127.0.0.1:8765` |
| Record | A 3, 2, 1 countdown, then a red border and a timer |
| Use this video | "Video saved." and the entry opens |
| Translate | A box under the button with a timer and three steps: Upload, Check video, Translate |
| Finished | "✓ Translation finished". The English is in **My journal entry**, marked as Sign-Speak's draft |
| Type in your journal entry | "Unsaved changes", then "Saved at" the time, about a second after you stop |
| Save entry | A green line under the button: "✓ Journal entry saved at" the time, and the file's location. Below it, **What you changed** compares your journal entry with Sign-Speak's translation |

**How long it takes:** translation can take a few minutes, so watch the timer. In our five real runs, Sign-Speak took about 35 to 45 seconds for clips of 32 and 40 seconds. Upload time depends on your connection.

Your entry is in `data/entries/`, in its own folder. `entry.md` links the video, Sign-Speak's unchanged translation, your journal entry and your changes. `changes.diff` holds the changes on their own.

## 5. If something goes wrong

- **The translation seems stuck.** If the timer is moving, it is still working. Do not start another. You can keep writing.
- **You see "The translation did not finish", or the app or computer stopped.** Your video is saved. Start the app again if needed and open the entry from **Entries**. If the button says **Check translation**, press it: this checks the job Sign-Speak already has and does not start a new one. If the button says **Translate to English**, no job was recorded, so pressing it starts a new job, which can use credit.
- **Translate again with this model.** This button appears when you already have a translation from the chosen model. It runs a new one, which uses more credit, and keeps the earlier one. With another model chosen, the button says **Translate with this model too**. You do not need either.
- **"The camera could not start."** Allow the camera for this page in the browser, close other apps that use it, and try again. Or press **Upload a video**.
- **"No API key found."** Stop the app, set the key again in the same terminal, and start the app from there.
- **"Port 8765 is in use."** Run `python server.py --port 8766` and open http://127.0.0.1:8766.
- **"The app was updated, but the server is still the old one."** Save your journal entry, stop the server with Ctrl+C, start it again, and reload the page.
- **"Not saved."** Your words are kept in this browser. If the server stopped, start it again; saving is retried every few seconds. If the entry was changed in another window, choose what to keep.
- **"This page is out of date."** Copy any unsaved text, then reload the page.
- **"This video has data the app cannot check for location details."** Nothing was sent. Record with the webcam, or export the video again. Some phone videos cause this.

## 6. Privacy and cost

- A video goes to Sign-Speak only when you press **Translate to English**, or when you translate again and Sign-Speak no longer has a copy. Pressing means that you and everyone in the video agree. Sign-Speak may keep it and train on it permanently, and this cannot be undone.
- Before sending, the app removes location, camera and date tags from a temporary copy. It does not check the picture or sound. Webcam recordings have no sound; an uploaded video's sound is sent.
- Each translation uses your Sign-Speak credit. In our runs, the billed time was the length of the video, once for each model. See Sign-Speak's site for prices.
- To delete an upload, open the entry, press **Delete entry** and choose **Delete here and at Sign-Speak**. To keep the entry on your computer, press **Undo** afterwards. They say the file is purged within 14 days, and that translations are kept for 30 days. Deleting does not undo any training use.
- Your key stays in the app on your computer and is sent only to Sign-Speak.
- A deleted entry stays in `data/trash/` until you empty the trash in **Deleted entries**, or until the automatic removal you chose. That includes the video.

## 7. What was tested

**Tested with the real Sign-Speak API:** the key check, upload, all four IRIS 5 models on one clip, a real webcam recording translated in the app and saved, and deleting an upload from the command line.

**Tested without the API:** browser-recorded MP4 and WebM, uploading a file, written entries, search, automatic saving, deleting, restoring and emptying the trash, keyboard use, wide and narrow screens, reduced motion, failure and resume, and offline tests (`python -m unittest discover tests`).

**Tested on:** Windows 11 with Python 3.12 and Chromium-based browsers.

**Not tested:** macOS, Linux, Firefox, Safari, other Python versions, iPhone videos, WebM with the real API, and videos longer than about 40 seconds.
