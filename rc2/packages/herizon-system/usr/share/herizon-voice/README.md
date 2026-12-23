# Herizon Voice for Beta 1.2

For Herizon Linux by JE Horizon, x86-64. Copy the .deb and SHA256SUMS into an empty folder, open a terminal there and run:

    sha256sum -c SHA256SUMS
    sudo apt install ./herizon-voice_1.2.4-beta.1.2+voice1_amd64.deb

Open Applications → Herizon Voice, or run herizon-voice as your normal desktop user. To keep the launcher handy, add it to your Xfce favorites. No reboot, signup or cloud speech service is needed. To remove it, run sudo apt remove herizon-voice.

## Voice control

Select your input in Sound Settings. Tap Listen (Alt+V inside the window), speak one English command, then tap Finish or wait seven seconds. Escape cancels. Recognized commands can run immediately. Unclear speech stays in the editable text box. Select Commands for the full list. Turn off Speak replies for visual responses only.

Try open files, open calculator, open text editor, open settings, open sound settings, open chat, volume up, mute, unmute, disk space, what time is it, or take a screenshot. Screenshot opens the desktop tool. The assistant does not accept shell strings, change accounts, delete files, shut down the PC or install updates. Apps you launch have their normal permissions and connections.

## Online research

Off by default. Say “research planet Mars” or type a topic, enable Online research and choose Wikipedia or Wiby. Check the text, then press Search online. Only the topic is submitted, along with normal HTTPS connection metadata. Wikipedia returns excerpts and article links. Web results are provided by Wiby (https://wiby.me/). Check sources before relying on excerpts. Open source hands the chosen URL to your browser.

Turning research off stops the current lookup, clears results and disables search and links. You can also say “turn off research” while idle. This cannot recall an already transmitted query or close a separate browser. The switch applies to this window, not all networking on the computer. Speech uses local CPU recognition and eSpeak NG. No microphone recording or query history is saved by this app.

## Build

Run bash build.sh /path/to/cache on a Debian-compatible amd64 host. The build verifies pinned hashes before extracting Vosk and its small English model. Local Intelligence provides the Wiby client, Wittlet provides speech text preparation, and the research worker follows the local growth reader’s timeout, fixed-provider and rate-limit handling. No social accounts, keys, or growth jobs are required.

