---
name: reel
description: Turn raw drift or racing footage into a finished vertical reel for Virtual Drift League. Use whenever the user uploads or points to video clips and wants a reel, short, edit or montage, or asks to change a reel made this way.
---

# Make a reel

`reels/reel.py` does the measuring and rendering. You are the editor: look at the pictures, choose, and check. It installs its own dependencies through `uv`; `reels/setup.sh` is not needed.

1. **Collect.** Make `reels/projects/<name>/footage/` and copy the clips in (chat uploads are in `/root/.claude/uploads/`). Put one song in `reels/projects/<name>/music/`. `projects/` is gitignored; never commit footage, the site is public. No song is fine: it cuts to a 140 bpm grid with engine sound.
2. **Analyze.** `reels/reel.py analyze reels/projects/<name>`. Then open every image in `work/sheets/`. The cyan box is the vertical crop.
3. **Plan.** `reels/reel.py plan reels/projects/<name> --seconds 18 --hook "First line|*key words*"`. Two to five words, true to what the footage shows. Never invent names, scores or results.
4. **Edit `plan.json`** from what you saw. The scores only measure motion and noise, so fix what they can't see:
   - Opening shot and the `hero` shot (on the drop) are the two best moments. End on a strong one.
   - Drop anything showing menus, empty track or only smoke.
   - `focus: [start, end]` moves the crop, 0 left to 1 right. Keep the car in the box, above all for locked-off cameras.
   - `fit: "wide"` shows the whole width when both cars of a tandem matter.
   - Don't put two similar angles side by side.
5. **Draft.** `reels/reel.py render ... --draft`, then open `work/result.jpg` (three frames per shot). Fix and repeat until every shot reads.
6. **Finish.** Render without `--draft`. It must print "all checks passed". Send `output/reel.mp4`, and `output/reel-no-music.mp4` for adding the song inside Instagram, with the "song starts at" time.

## Shot fields

| Field | Meaning |
|---|---|
| `clip`, `at` | file, and the second the action peaks |
| `beats` | length |
| `speed` | `steady`, `hit` (fast in, slow-mo on the beat, out), `rush`, `slow`, a number, or `[[beat, speed], ...]` with `hit_beat` |
| `focus`, `zoom`, `fit` | framing |
| `enter: "whip"`, `flash`, `shake` | effects; keep `flash` and `shake` for the biggest one or two hits |

The beats before the `flash` shot must add up to the same total, or the drop slips off the music. Change `first_beat` in `music` by the same number (times `beat_step`) if you change them.

Titles: `{"text", "from_beat", "beats", "y"}`. `|` breaks the line, `*word*` gets the red block. Keep them between y 250 and 1450, clear of Instagram's buttons.

Brand name, colours, grade and sound mix are in `reels/brand.json`. When the user corrects the style, change it there so it sticks.

Talking to camera is not covered: there are no speech cuts or captions yet.
