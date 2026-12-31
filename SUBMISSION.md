# Submission draft

Entries are final once sent. Replace everything in [brackets].

**Project name:** ASL Journal

**Short description (one-line pitch):**
Hearing people can speak a journal entry aloud; we sign ours. Sign to your webcam, correct the English draft from IRIS 5, and save it all on your own computer. A video is sent to Sign-Speak only when you press Translate.

**What problem does it solve, and who is it for?** (1000 max)
Hearing people can speak a journal entry aloud. We sign ours. But journaling apps expect typing or speech, so many signers have to journal in a second language. ASL Journal is for Deaf and hard of hearing people who want to journal in ASL and still have text to read, search and keep. You sign to the webcam, review the recording, and ask Sign-Speak for an English draft of your journal entry. Click a line of the draft to jump to that moment in the video, slow the video down, and correct the English. The app never replaces your signing: the original video stays the source, Sign-Speak's translation is kept unchanged and labelled, and your journal entry is saved separately. The app shows each word you removed or added. All of it is linked from one plain Markdown file on your own computer. Nothing is sent until you press Translate, and a notice beside the button says plainly what sending means. Everything is visual, works by keyboard, and never depends on sound.

**Which parts are new?** (1000 max)
All of it was built during the Submission Period: the Sign-Speak API client, the local server, webcam recording and video upload, the translation and editing screen, the Markdown entry format, the journal itself (written entries, automatic saving, search, calendar, tags, dates, trash, export, print and an optional password lock), the replay demo and the tests. The visual style borrows from my own earlier design mockup, but no program code from that mockup is used. AI coding tools helped write the code.

**Working prototype:**
https://caleadfooter.github.io/asl-journal-hackathon/ replays one real, dated IRIS 5 result, with no key needed. To run the live version with your own Sign-Speak key, follow the judges' guide: https://github.com/caleadfooter/asl-journal-hackathon/blob/main/JUDGES.md. It needs only Python and a browser.

**Demo video:** https://youtu.be/BN67f7wgH6U

**How is Sign-Speak's technology integrated?** (1000 max)
IRIS 5 turns the signed entry into the first English draft. The local server uploads the video with POST /v1/files, polls GET /v1/files/{id} until it is ready, starts POST /v1/sign/translations with an iris.5 model and an Idempotency-Key, then polls GET /v1/sign/translations/{id}. It saves the exact reply. The timed segments become clickable lines that move the video to that moment. One upload is reused, so you can compare glimpse, glance, view and gaze on the same entry. IDs are saved as they arrive, so after an interruption you can press Check translation to check the same job. GET /v1/models checks the key, and DELETE /v1/files/{id} removes the uploaded copy. The key stays in the local server and never reaches the browser.

**Technical verification** (1000 max)
Code: https://github.com/caleadfooter/asl-journal-hackathon. The build can be checked against API usage: between about 10:54 PM on December 30 and 1:12 AM on December 31, 2026 (Pacific), 6 clips were uploaded and 9 translations completed: 1 with iris.5.glimpse, 4 with glance, 2 with view and 2 with gaze, about 316 billed seconds in total. The first clip (39.9 seconds) ran through all four models, and the hosted demo replays its iris.5.gaze result. The others were recorded in the app.

**Code repository link:** https://github.com/caleadfooter/asl-journal-hackathon
