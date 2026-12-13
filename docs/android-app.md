# JARVIS on your Android phone

JARVIS is a local voice assistant. Your Windows PC does the thinking: it runs the language model, speech recognition and text-to-speech. The Android app is the face of JARVIS. It uses your phone's microphone to hear you and its speaker to answer, and it shows the conversation on screen. Nothing is sent to the cloud. Everything stays on your home network.

## 1. What the app does

- **PC = brain.** JARVIS runs on your PC and answers your questions.
- **Phone = face, microphone and speaker.** The app records what you say, sends it to the PC, and plays the spoken reply.
- **Nothing goes to the cloud.** Speech and answers travel only between your phone and your PC, over your home Wi-Fi.

## 2. Requirements

- A Windows PC running JARVIS, started with LAN mode on (see "Start JARVIS for the phone" below).
- The phone and the PC on the **same home Wi-Fi network**.
- An Android phone. The app was tested on a **Redmi Note 10 Pro running Android 13**. Android 8 or newer is expected to work, but that is not tested.
- The app is a **debug build**, not from the Play Store. You install it yourself (see section 3).

## 3. Install the app

You need the APK file, `app-debug.apk`. Build it on the PC (needs Node.js and Android Studio, which provides the Android SDK and Java):

```
powershell -ExecutionPolicy Bypass -File .\scripts\build-android.ps1
```

The result is `mobile\android\app\build\outputs\apk\debug\app-debug.apk` (about 4 MB). The first build downloads Gradle and the Android libraries and takes several minutes. Add `-Install` to install it over USB right away.

### (a) Copy the APK to the phone and install it

1. Copy `app-debug.apk` to the phone (USB cable, cloud drive, or a messaging app).
2. Open the file with your phone's file manager or browser.
3. If Android asks, allow **"Install unknown apps"** for that file manager or browser. The exact menu name may differ by MIUI/HyperOS version.
4. Tap **Install**, then **Open** when it finishes.

### (b) Install over USB with adb (for developers)

1. On the phone, open **Settings > About phone** and tap **OS version** seven times to enable **Developer options**.
2. Open **Settings > Additional settings > Developer options** and turn on **USB debugging**.
3. On Xiaomi phones, also turn on **Install via USB**. This may require being signed in to a Mi account.
4. Connect the phone by USB, accept the debugging prompt on the phone, then run:

   ```
   adb install -r app-debug.apk
   ```

The menu names may differ by MIUI/HyperOS version.

## 4. Start JARVIS for the phone

On the PC, open a PowerShell window in the repository folder and run:

```
powershell -ExecutionPolicy Bypass -File .\scripts\run-jarvis.ps1 -Lan
```

- If your models are in another folder, set `JARVIS_DATA_DIR` first.
- JARVIS prints a **pairing link** that looks like `http://<pc-ip>:8766/#pair=<token>`, and a **QR code**. Keep that link private.
- The ports are **8765** (WebSocket, used by the app) and **8766** (web UI).
- LAN mode is off unless you pass `-Lan` or set `[core] lan = true` in `config\jarvis.toml`.
- If the PC has more than one network connection, set `[core] lan_host` in the config to the address you want the phone to use.
- Run with `-Lan -NewToken` to create a new pairing token.

### Windows Firewall rule (once, as administrator)

If the phone cannot connect, Windows Firewall may be blocking ports 8765 and 8766. Open PowerShell **as administrator** and run:

```
New-NetFirewallRule -DisplayName "JARVIS phone access" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765-8766 -RemoteAddress LocalSubnet -Profile Private,Public
```

## 5. First run on the phone

1. Open **JARVIS** on the phone.
2. When asked, **allow microphone access**. The app cannot hear you without it.
3. **Pair** the app with your PC on the "Pair this phone" screen. Either paste the whole pairing link JARVIS printed into the code field, or type the PC address and the pairing code (the part after `#pair=`). To change it later, tap the connection status at the top of the app.
4. Once paired, **hold the talk button** and speak. Release the button when you finish. JARVIS answers out loud.
5. You can also **type a message** if you prefer, or if the room is noisy.

The first start after you launch JARVIS on the PC can be slow, because the language model is loading. Wait a moment before asking your first question.

## 6. Update and uninstall

**Update:** Install the new APK over the old one. Your pairing is kept.

- Copy the new file to the phone and install it as in section 3(a), or run:

  ```
  adb install -r app-debug.apk
  ```

**Uninstall:** Open **Settings > Apps > JARVIS > Uninstall**, or long-press the app icon and choose uninstall. This removes the app and its pairing from the phone. It does not change anything on the PC.

## 7. Troubleshooting

**The app cannot connect to the PC**

- Check that the phone and the PC are on the **same Wi-Fi network**. A guest network or a second router often breaks this.
- Check that you are using the **right PC address**. If the PC has several network connections, set `[core] lan_host` in the config.
- Check the **firewall rule** from section 4.
- Check your router for **"AP isolation"** or **"client isolation"**. Turn it off for your home network, because it stops phones from reaching other devices.

**Pairing is rejected**

- The pairing token may have changed. Run `run-jarvis.ps1 -Lan -NewToken` on the PC, then pair again with the new link.

**The microphone does not work**

- Open **Settings > Apps > JARVIS > Permissions** and allow **Microphone**.

**There is no sound**

- Turn up the phone's **media volume**, not only the ring volume.
- Check that the phone is not in silent mode.

**JARVIS is slow to answer**

- The PC may be busy with other programs. Close heavy programs and try again.
- The first start loads the model, so the first answer takes longer.

**The app closes in the background**

- Battery optimisation may close JARVIS while it is not on screen. Go to **Settings > Apps > JARVIS > Battery** and choose **No restrictions** or **Unrestricted**. The exact menu name may differ by MIUI/HyperOS version.

## Use JARVIS away from home

Opt-in, through a free [Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/)
(no account, no router or firewall changes):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Tunnel        # once: downloads cloudflared
powershell -ExecutionPolicy Bypass -File .\scripts\run-jarvis.ps1 -Tunnel
```

It prints an `https://<random-words>.trycloudflare.com/#pair=<token>` link. Paste it into the app's pairing
screen, or open it in a phone browser (where push-to-talk also works, because the page is secure).

**Read before using it:**

* **Anyone who has the link can use JARVIS on your PC.** Do not share it. `-NewToken` revokes it.
* In this mode every client needs the code, including ones on the PC. The language model server is not exposed.
* Traffic passes through Cloudflare, which can see the conversation (encrypted to Cloudflare, not end to end).
* The PC must stay on. The address is different on every run, so you pair again each time.
* Quick tunnels have no uptime guarantee. A permanent address needs a Cloudflare account and a domain (not set up here).
* Stop JARVIS (Ctrl+C) to close the tunnel.

## 8. Privacy and security

- Without `-Tunnel`, JARVIS is for your **home network only**. Do not run that mode on public Wi-Fi.
- Traffic between the phone and the PC is **not encrypted** on the local network. It is protected by the **pairing token**, which only paired devices know.
- **Keep the pairing link private.** Anyone with it can pair with your PC.
- If the link is exposed, or you no longer use a paired phone, run `run-jarvis.ps1 -Lan -NewToken` to make a new token and pair again.

## Known issues

Voice over the internet tunnel on mobile data **works** (question transcribed, reply shown), but it feels slow:
a delay before the microphone starts, and a delay before speech plays.

Two voice questions measured from the PC logs:

| Stage | Question 1 (4 words misheard) | Question 2 ("What's El Nino effect?") |
|---|---|---|
| Button press to microphone streaming | not logged | not logged |
| Release to last audio frame received | not logged | not logged |
| Audio received | 1.4 s | 4.0 s |
| Speech recognition (decode) | 0.11 s | 0.59 s |
| LLM first word, after the transcript | about 0.7 s | about 0.9 s |
| Full reply text, after the transcript | about 1.5 s | about 4.6 s |
| First speech audio sent / played on the phone | not logged | not logged |

The first voice question after a start also waited for the speech recognition model to load (9.1 s).
The tunnel itself added little when measured from the PC (ping 12 ms, connection setup 0.6 s); the mobile
network's share was not measured.

Likely causes (not yet confirmed) and ideas:

* **Microphone starts late:** the app opens the microphone on every press. Keep it open while the app is in the foreground.
* **First question slow:** load speech recognition at startup when phone access is on.
* **Speech starts late:** a sentence is synthesised only once complete (about 1.5 s on the test PC). Use 4 synthesis threads (about 0.4 s faster) and start on a shorter first phrase.
* **Mobile data:** audio is uncompressed (about 256 kbit/s up, 384 kbit/s down). Compress it (Opus) and buffer a little more on the phone.
* **Speech not heard** (first test, over USB): possibly Android switching to call-style audio after the microphone is used. Unconfirmed.
* **No timing logs:** add per-turn timestamps on PC and phone first, so the stages above can be measured.
