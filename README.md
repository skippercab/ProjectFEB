# Rider

**A magical bridge from plan to performance.**

Rider is a macOS desktop app that connects Planning Center and Ableton Live. Give it a service plan, point it at your Multitracks stems folder, and it builds a complete, ready-to-open Ableton set: grouped and routed tracks, click, section markers read from the guide, transitions, pads, playbehind loops and matched levels.

---

## Download & Install (macOS — no coding required)

> **This is the only section you need if you just want to run Rider.**

### Step 1 — Download the DMG

1. Go to **[github.com/skippercab/ProjectFEB/releases](https://github.com/skippercab/ProjectFEB/releases)**
2. Under the latest release, click **`Rider-2.2.3.dmg`** to download it.

### Step 2 — Install the app

1. Open the downloaded **`Rider-2.2.3.dmg`** file (double-click it in your Downloads folder).
2. A window will appear showing the Rider icon and an Applications folder.
3. **Drag the Rider icon onto the Applications folder.**
4. Once copied, eject the DMG (drag it to the Trash or press ⌘E).

### Step 3 — Open Rider for the first time

Because Rider isn't distributed through the Mac App Store, macOS will show a security warning the first time.

1. Open your **Applications** folder (Finder → Go → Applications).
2. **Right-click** (or Control-click) on **Rider** and choose **Open**.
3. Click **Open** in the dialog that appears.

After that first launch you can open Rider normally by double-clicking it or keeping it in your Dock.

### Updating Rider

Your settings are stored inside the app, so replacing Rider with a newer version clears them. To keep them, copy these two files out of the old app first (right-click Rider → **Show Package Contents**), then put them in the same places in the new one:

- `Contents/config/settings.json`
- `Contents/Resources/config/preferences.json`

`settings.json` holds your Planning Center login, so don't share it.

---

## First-time setup

When Rider opens for the first time it will ask you to configure a few things. You only need to do this once.

### Planning Center API credentials

Rider needs read access to your Planning Center account.

1. Go to [api.planningcenteronline.com/personal_access_tokens](https://api.planningcenteronline.com/personal_access_tokens) and sign in.
2. Create a new **Personal Access Token** in the upper right corner.
3. Copy the **Application ID** and **Secret** into Rider's Settings screen.

### Multitracks stems folder

Point Rider at the folder on your computer where your downloaded Multitracks stems live. Rider supports all common folder layouts (flat, `MultiTracks/`, `Samples/Imported/`, etc.).
macOS `._` metadata files are ignored; they are not audio stems.

### Ableton template

Nothing to set up. Rider includes its own template and builds every set from a copy of it.

### Output folder

Choose where Rider should save the finished Ableton project folders.

### Pads, countdown and cue words (optional)

These audio files are not included in the download. By default Rider looks for them in the Summers Corner "Ableton Starter Files" folder on OneDrive. To use your own, save Settings once, quit Rider, then edit the `ableton` section of `Rider.app/Contents/config/settings.json`:

| Setting | What it is |
|---------|------------|
| `pads_folder` | Key pads |
| `countdown_folder` | Countdown audio |
| `guide_words_folder` | Cue word samples. Rider can already read guides without them |
| `loudness_targets` | Target level (LUFS) for each kind of stem |
| `finish_sets` | `false` skips transitions, loops, pads and levels |

---

## How to generate a setlist

1. Launch Rider.
2. Choose your **Service Type** and **Plan date** from the dropdowns.
3. Rider fetches the song list from Planning Center, shows the worship sections it found, and searches your stems folder.
4. Review the matched stems. Resolve any unknowns if prompted (Rider remembers your choices for next time).
5. Click **Generate**. Rider builds the `.als` file and opens the output folder when done.
6. Read the **To check** list, then open the project in Ableton Live.

On macOS, diagnostic logs are saved to `~/Library/Logs/Rider/rider.log`. If generation fails, Rider displays the underlying error when available.

---

## What Rider builds

- **Song markers** at the correct beat positions — including sets with more than 4 songs
- **Click track clips** with the correct meter (4/4 or 6/8) and song color for every song
- **MIDI CUES** on Network (SMC MIDI NETWORK BRIDGE), channel 11: two bars after each song marker, a one-beat note at velocity 127 and release velocity 0, starting at MIDI note 50 and increasing by one per song. Countdown and PAD markers do not send cues on this track. A set supports up to 78 song cues.
- **Section markers on the guide's spoken cues**, read from the guide audio (see [How Rider reads guides](#how-rider-reads-guides))
- **Tempo from the stems**: the BPM in the song folder name (`Song Title (Db) [102]`) wins over Planning Center, and Rider tells you when they differ
- **Transitions**: songs in a worship block run straight into each other; a PAD and LOOP section comes before each later block (a block starts after a speaking moment: any non-song item with a length, or one named like Message, Welcome or Prayer. Headers, song tags and rehearsal notes don't count). Any order works, such as 1 + 3 + 3 or 3 + 1, and Rider lists the sections it found before you generate
- **Playbehind loop** after the last song of each block, built from a chorus (or the refrain, tag or bridge when the guide never calls a chorus). Deactivated parts and vocals are never in it
- **Key pads** for every song, fading in during the PAD section
- **Live parts deactivated** (drums, bass, main acoustics, main piano, lead vocals), not deleted
- **Matched levels**: each bus is set to the same loudness in every song using the group faders (guide by clip gain), within -12 to +6 dB
- **A "To check" list** when generation finishes, such as songs that run longer than planned. Rider does not shorten songs
- **A readable view on open**: every group unfolded, compact rows, automation lines off, returns hidden and the whole set in view from the start
- **Grouped track hierarchy** that mirrors your configured return bus layout — if you have 3 return buses (Perc / Bass / Lead) you get 3 sub-groups per song; if you have 6, you get 6
- **Stem routing on the group**, not on individual tracks — move a guitar from Strings to Lead in Ableton and it automatically inherits the new routing
- **Lead Guitar placeholder** in every song so the slot is always visible even when no stems are present
- **Regen exports** use numbered suffixes (`- Regen 1`, `- Regen 2`, …) so older sets are never overwritten

---

## How Rider reads guides

Rider listens to each song's guide track and puts a marker wherever a section is called.

- It compares the guide with fingerprints (coarse spectra, not audio) of the cue voices it has learned. This works offline and needs only the guide track.
- If the song folder also has the Ableton session from MultiTracks, Rider uses its section names and takes the timing from the guide. Most songs don't have one, and it isn't needed.
- If the guide counts a different meter than Planning Center, the guide wins.
- If Rider can't read a guide, for example one in a new voice, the song gets estimated markers and is listed under "To check". When running from source, Rider can also try speech recognition (`faster-whisper`), which is not part of the packaged app.

---

## Return bus layout

Rider's track grouping adapts to however you have your return buses configured in Settings. The default layout is:

| Slot | Name | Handles |
|------|------|---------|
| A | Perc | Drums, loops, percussion |
| B | Bass | Bass |
| C | Lead | Lead lines, guitars |
| D | Strings | Strings, orchestra, guitars |
| E | Keys | Keys, piano, synth, pads |
| F | Vocals | Lead vocal, BGVs |
| G | Click | Click track |
| H | Guide | Guide / scratch track |

You can add, remove, or rename buses in Settings and Rider will build the session to match.

---

## Rebuilding from source (developers only)

```bash
git clone https://github.com/skippercab/ProjectFEB.git
cd ProjectFEB
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

The base template, `template/riderBaseTemplate.als`, is not in this repository. Copy it from an installed Rider: `Rider.app/Contents/Resources/template/`.

Run the main tests with:

```bash
PYTHONPATH=src python -m pytest tests/test_set_finisher.py tests/test_midi_song_cues.py tests/test_stem_appledouble.py
```

### Rebuild the distributable app

```bash
# Build the .app
source .venv_build/bin/activate
pyinstaller --clean --noconfirm Rider.spec

# Package as DMG (the build never includes config/settings.json, so no Planning Center login ships)
dmgbuild -s dmg_settings.py -D app=dist/Rider.app "Rider" dist/Rider-2.2.3.dmg
```

For development on one Mac, this script instead makes a small launcher app that runs Rider from this source folder, and offers to install it to `/Applications` (replacing the Rider there):

```bash
bash build_app.sh
```

---

## Troubleshooting

**"Rider is damaged and can't be opened"**
Open Terminal and run:
```
xattr -dr com.apple.quarantine /Applications/Rider.app
```
Then try opening again.

**No service plans found**
Verify your Planning Center API credentials in Settings and confirm the selected service type has plans.

**No stems found for a song**
Check that the song folder exists inside your configured stems folder and that the folder name is close to the Planning Center song title. Rider uses fuzzy matching but a very different name may not match.

**Generated set looks wrong / I already generated this plan**
Rider auto-increments the filename (`- Regen 1`, `- Regen 2`, …). Open the latest Regen file in your output folder.

**App opens but shows a blank window**
Check `~/Library/Logs/Rider/rider.log` for error details.

---

## Project layout

```
src/projectfeb/
  core/        configuration, data models
  services/    Ableton generation, set finishing, guide reading, Planning Center API, stem discovery
  data/        cue voice fingerprints
  ui/          CustomTkinter interface
config/        settings.json, preferences.json
template/      template samples and MIDI map
tests/         automated tests
img/           app icon and DMG assets
font/          Gotham Narrow typeface
```

---

## License

MIT License.