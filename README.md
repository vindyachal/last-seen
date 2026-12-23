# Last Seen

Show it a video, a photo or your camera. Then ask questions, by typing or by voice.

> **You:** "Hey, where did I put my glasses?"
> **Last Seen:** "I last saw the glasses today at 15:01, on a textured surface…" *(and shows the picture)*

It looks at videos, photos or a live camera, and keeps a picture and a short description of each moment.
**Everything runs on your own Mac or iPhone.** No picture, video or sound is sent to the internet.

![Last Seen answering a question about a made-up test photo](docs/screenshot.png)

**Status: early test version.** It has been tested with made-up scenes and a few videos, not yet with weeks of real life.

## Start on a Mac

For the iPhone app, see [below](#iphone-app).

You need a Mac with Apple silicon, Google Chrome, Python 3.9 to 3.13 and about 2.5 GB of disk space.
macOS may ask to install Apple's command line tools the first time you use Python.

    git clone https://github.com/vindyachal/last-seen.git
    cd last-seen
    ./setup.sh      # once: downloads the AI models (1.7 GB) and tools
    ./run.sh        # starts the app and opens http://localhost:8765

- **Watch with camera:** remembers moments while the tab is open: things put down or taken away, and what people hold.
- **Record a video:** saves a whole video from your camera. Show each thing for 3 seconds or more, then ask about it.
- **Add a video or photo:** from your phone, including iPhone HEIC photos. Answers play a video from the right moment.
- **What happens in it?** "Describe the video" tells the whole story. "What is happening at 14 seconds?" looks at that
  exact moment. Or pause a video, or open any picture, and ask about what is on the screen.
- **Where and when was it taken?** Shows the town, GPS position and date saved in the file. The town is found without internet.
- **Use on phone:** press it on the Mac and scan the code with your phone. See [below](#on-your-phone).
- **Voice:** tap the microphone and speak, or hold it down. Or switch on *Listen for "Hey…"* and say "Hey, where are my keys?"
- **Home cameras:** `./run.sh --camera "Hall=rtsp://user:password@192.168.1.20/stream"` (not yet tested with a real camera)

Other options: `--keep-days 7` (0 keeps memories until you delete them), `--data FOLDER`, `--port 8765`.

## On your phone

Your phone opens the app over your home Wi-Fi. The AI and all memories stay on the Mac, so the Mac must be on, with its lid
open and Last Seen running.

1. On the Mac, press **Use on phone**. Scan the code with the phone's camera and open the link.
2. The phone warns that it doesn't know this Mac. That is expected: the certificate was made on your Mac, not bought from a
   company. iPhone: *Show Details*, then *visit this website*. Android: *Advanced*, then *Proceed*.
   If the page doesn't load at all, check that the phone is on the same Wi-Fi (not mobile data or a guest network) and that
   any VPN is off. Some routers block devices from seeing each other: look for "AP isolation" or "client isolation".
3. For an icon, open **Put Last Seen on your home screen** on the phone page and follow the steps.

Phone use is off until you press the button. A phone needs a 6-digit code once; a code works for 10 minutes, once, and is
cancelled after 5 wrong tries. *Remove* disconnects a phone at once. It doesn't work away from home. Don't open port 8766
on your router: this is made for a home network, not for the internet.

## iPhone app

`ios/` holds an app that does the same on an iPhone, with the AI running on the phone itself. No Mac or internet is needed after the
first download (1.6 GB).

- Take or add photos and videos, or let it watch through the camera while the app is open.
- Ask by typing or by voice, and hear the answer. Speech is turned into text on the phone.
- "Where are my keys?", "What happens at 14 seconds?", "Describe the whole video", "Where was this photo taken?"
- Everything it remembers is on the phone, sorted by day. Delete one memory or all of them.

Not in the iPhone app: the hands-free "Hey", noticing that something was taken away, and watching while the phone is locked or
another app is open (iPhones don't allow it). On a real iPhone, the microphone, the live camera and the speed are not tested yet.

It isn't in the App Store, so you build it yourself. You need a Mac with Xcode 27, an iPhone with iOS 18 or later, a cable and an
Apple ID.

1. Run `ios/setup.sh`, then open `ios/LastSeen.xcodeproj`.
2. Under *Signing & Capabilities*, choose your team and change the *Bundle Identifier* to one of your own, such as
   `com.yourname.lastseen`. Apple allows each identifier only once.
3. Choose your iPhone at the top and press Run. The phone asks you to switch on *Developer Mode* (Settings › Privacy & Security)
   and, with a free Apple ID, to trust your certificate (Settings › General › VPN & Device Management).

With a free Apple ID the app works for 7 days, then has to be installed again.
`ios/tests/run.sh` checks the app's rules on the Mac. Add `PHOTO.jpg "a question"` or `VIDEO.mp4` to try the AI too.

## How it works

    camera or video ─► notice a change ─► describe it ─► save picture + words
                        OpenCV            Qwen3-VL        SQLite
    voice ─► text ─► find the memory ─► answer + picture ─► spoken aloud
             whisper.cpp   rules + Qwen3-VL                 the Mac's own voices

"Where is…" questions are answered by fixed rules: the newest real sighting, plus any later moment when the thing
disappeared. A small AI model mixed up memories when it was left to decide this by itself.

| File | What it does |
|---|---|
| `server.py` | Notices changes, remembers, answers, and serves the local page |
| `origin.py`, `places.tsv.gz` | Reads GPS and date from photos and videos; names the nearest town |
| `phone.py` | Phone use: encrypted connection and pairing |
| `web/` | The page: camera, microphone, answers |
| `setup.sh`, `run.sh` | Install and start |
| `tests/` | `PYTHONPATH=libs python3 -m unittest discover tests` (no AI model needed) |

## Privacy

- The page answers only to this computer and to phones you paired. It refuses other websites and devices.
- GPS positions are read and named on this computer. Only if you click *Open in Apple Maps* is that position sent to Apple.
- Sound is turned into text and thrown away. It is never saved.
- Camera memories are deleted after 7 days. Videos and photos stay until you delete them.
- *Delete everything* removes all pictures, videos and descriptions.
- Pictures are **not encrypted**. Anyone who can open the `data` folder can see them.
- Tell the people around you, and get their agreement, before you leave a camera running. Recording rules differ by place.

## Known limits

- Very small or distant things may be missed or misnamed. Point the camera at a table or shelf, not a whole room.
- It can't see inside pockets, bags or drawers. It tells you the last place it saw something.
- It doesn't know whose keys they are, or who took them.
- It sees recorded videos but doesn't listen to them yet.
- Answers are in English. Spoken questions in other languages are translated first, with mixed results.
- It isn't instant. On an M1, each look takes 5 to 10 seconds, so quick actions can be missed while watching. A recorded
  video takes about twice its length to process.
- Descriptions come from a small AI model. It can misname things or miscount people, so check the picture.
- A place is only given when the file has GPS. WhatsApp and some sharing options remove it. Videos recorded in this app and
  live camera pictures have none.
- "What was I holding?" may name only one of several things.
- It needs about 2.5 GB of free memory. If the AI engine runs out, the app restarts it once and then tells you.
- Phone use has been tested with a simulated phone, not yet on many real ones.
- Don't rely on it for safety, medicine or security.

## Next

1. A week of real use, counting how often "where is…" is right. The goal is 8 out of 10.
2. Understand speech in recorded videos.

## Licence

MIT, see [LICENSE](LICENSE). The downloaded parts have their own licences: [THIRD_PARTY.md](THIRD_PARTY.md).
