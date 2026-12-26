# Project Jarvis

A voice assistant for Windows that listens for its name, answers in a dry British manner, works your computer for you, and shows any place on earth from above.

This project was made for fun, and to learn how voice, vision and desktop control fit together. The code was written with the help of an AI coding assistant.

![The main screen](docs/screen.jpg)

## What it does

| | |
|---|---|
| **Wake word** | "Hey Jarvis" is heard on the computer itself. Nothing goes to Google until the name is said. After a quiet minute it waits for the name again. |
| **Works the computer** | Opens websites and apps, searches, clicks, scrolls and types. It asks before it sends, deletes or pays. |
| **Aerial view** | "Show me India Gate", then "zoom in" or "left". Live flights, ships, earthquakes and satellites on the same globe. |
| **Pilot's view** | "Pilot's view over Delhi" looks forward from a real plane in the air, drawn from its live position. It is not a real camera. |
| **Hand control** | A closed fist turns the globe. Your hand can also move the mouse, and a pinch clicks. |
| **Instant skills** | Weather, timers, reminders, notes, volume, music, screenshots and a morning briefing, with no AI call. |
| **Files** | Makes Word, Excel, PowerPoint and PDF files by voice. |
| **Private mode** | "Go local" uses a model in LM Studio or Ollama in place of Gemini. |

## How it works

```mermaid
flowchart LR
  Mic[Microphone] --> Wake["Wake word<br>Whisper tiny, on the computer"]
  Wake --> Skills[Instant skills]
  Wake --> Live[Gemini Live]
  Live --> Engine["Desktop engine<br>finds buttons by name, clicks, types"]
  Live --> Voice["Voice<br>Kokoro on the computer, or Fish Audio"]
  Cam[Camera] --> Hand["Hand reader<br>MediaPipe, in the window"]
  Hand --> Globe[Globe]
  Hand --> Mouse[Mouse]
  Skills --> Globe
```

The app is Python with a small local web server. The screen is plain HTML, CSS and JavaScript in an Edge window.

## Set it up

You need Windows 10 or 11, Python 3.13 (x64), [Inno Setup 6](https://jrsoftware.org/isinfo.php) and a [Gemini key](https://aistudio.google.com/apikey).

```powershell
powershell -ExecutionPolicy Bypass -File .\BUILD_JARVIS.ps1
```

The setup file appears in `installer-output`. For the globe, run this once after installing:

```powershell
powershell -ExecutionPolicy Bypass -File .\SETUP_GODS_EYE.ps1
```

Keep this folder afterwards, because the globe runs from it. The commands you can say are in [JARVIS_GUIDE.txt](JARVIS_GUIDE.txt).

## Privacy

- After the wake word, your voice and screen go to Google while you talk. On a free key Google may use them, so do not open confidential work. Use private mode for that.
- The camera is off until you ask for it. The picture is read inside the window. It is not shown, saved or sent.
- Keys are typed in the app and kept encrypted by Windows on your computer.

## Known limits

- Windows only. Tested on one laptop.
- The globe shows satellite photos from above. There is no street view.
- Hand control needs good light and a hand about an arm's length from the camera.
- The setup file is not signed, so Windows shows a warning.

## Credits

Built on [Open Skydive](upstream/open-skydive-main/LICENSE) (MIT), which does the screen reading and mouse work. The globe is [God's Eye View](https://github.com/bilawalsidhu/gods-eye-view) by Bilawal Sidhu (MIT), downloaded separately. Some of its data sources are for non-commercial use only. Places come from OpenStreetMap through [Photon](https://photon.komoot.io). The full list is in [THIRD_PARTY_NOTICE.txt](THIRD_PARTY_NOTICE.txt).

This is a fan project, inspired by the AI assistants of science-fiction films. It is not connected with Marvel or Disney. It uses no film material and no actor's voice.

## License

[MIT](LICENSE)
