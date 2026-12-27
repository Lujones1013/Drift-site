# Reels

## From raw footage

Give Claude your clips and a song and ask for a reel. It uses `reel.py`, which finds the action, cuts to the beat, ramps the speed, grades, titles and mixes it into a 1080x1920 file.

- Record at 60 fps or higher. 30 fps footage can't do deep slow motion.
- 1440p or 4K stays sharper, because a widescreen clip is cropped to vertical.
- Turn the in-game music off and leave engine sound on.
- Use a song you have the rights to, or post the no-music version and add the song in Instagram.

The look is set in `brand.json`. The font is Barlow Condensed (SIL Open Font License, in `fonts/`).

## Other tools


Run `reels/setup.sh --latest` before making a reel to get the newest tools. If a new version breaks something, run `reels/setup.sh` for the tested ones. It installs everything except Blender into `reels/tools/` (about 1 GB, not committed).

| Tool | Use it for | Start here |
|---|---|---|
| [lemo-opuscar](https://github.com/lemomo-ai/lemo-opuscar) | Whole films in 99 styles | `tools/lemo-opuscar/AGENTS.md` |
| [video-shotcraft](https://github.com/Vincentwei1021/video-shotcraft) | Product/site promos, shot recipes (Remotion) | `tools/video-shotcraft/SKILL.md` |
| [mcp-for-blender](https://github.com/ahujasid/mcp-for-blender) | 3D scenes in Blender | On a computer with Blender: `uvx mcp-for-blender@latest setup` |
| [manim](https://github.com/ManimCommunity/manim) | Diagrams, animated graphics | `tools/venv/bin/manim` |
| [pixelfx](https://github.com/patch-gg/pixelfx) | Pixel art effects | `tools/pixelfx/skills/pixelfx/SKILL.md` |
| [librosa](https://github.com/librosa/librosa) | Finding beats to cut on | `tools/venv/bin/python` |
| [react-three-rapier](https://github.com/pmndrs/react-three-rapier) | 3D physics | `tools/node` |

## Notes

- Reels are 1080x1920. lemo-opuscar defaults to 1920x1080, so ask for vertical.
- lemo-opuscar needs ffmpeg 7+. Ubuntu 24.04 ships 6.1.
- lemo-opuscar: films you make are yours, commercial included. Its guides (`.md` files) are CC BY-NC, so don't republish them.
- video-shotcraft uses Remotion, which is free for individuals and small teams; larger companies need a licence. Some of its audio needs credit.
