---
name: "video"
description: "Use when a task involves a video or animation (mp4, webm, mov, mkv, gif, ...) whose content matters, such as a screen recording of a bug: extract frames with ffmpeg and look at them. Audio cannot be transcribed here."
---

# Video files

You cannot watch a video directly. Extract still frames with ffmpeg, then open
them with your image-viewing tool. Choose frames deliberately: a few dozen
well-placed frames show more than hundreds of near-identical ones.

## Workflow

1. Inspect the file:
   ```
   mkdir -p /tmp/video
   ffprobe -v error -show_entries format=duration:stream=index,codec_type,codec_name,width,height,avg_frame_rate -of compact /media/clip.mp4
   ```
   This gives the duration in seconds, the resolution, and whether there are
   audio or subtitle streams.
2. Get an overview with about 20-40 evenly spaced frames. Set `fps` to the
   number of frames divided by the duration, for example `fps=30/45` for a
   45-second clip:
   ```
   ffmpeg -hide_banner -v error -i /media/clip.mp4 -vf "fps=30/45,scale='min(1280,iw)':-2" /tmp/video/overview_%03d.png
   ```
   Frame `n` is at about `(n - 1) * duration / count` seconds.
3. Find the moments where the picture changes. Scene detection keeps only
   frames that differ from the previous one, and `showinfo` logs their times:
   ```
   ffmpeg -hide_banner -i /media/clip.mp4 -vf "select='gt(scene,0.05)',showinfo,scale='min(1280,iw)':-2" -fps_mode vfr /tmp/video/change_%03d.png 2> /tmp/video/change.log
   grep -o 'pts_time:[0-9.]*' /tmp/video/change.log
   ```
   The `n`-th time in the log belongs to `change_%03d` number `n`. A threshold
   of 0.05 suits screen recordings, where a UI change touches few pixels; use
   0.2-0.3 for camera footage. If it yields no frames, lower it; if it yields
   more than about 60, raise it.
4. Zoom in on a moment. Put `-ss` and `-to` (seconds or `MM:SS`) before `-i`
   and sample densely, or grab the single frame at one time:
   ```
   ffmpeg -hide_banner -v error -ss 12 -to 14 -i /media/clip.mp4 -vf fps=10 /tmp/video/zoom_%03d.png
   ffmpeg -hide_banner -v error -ss 12.5 -i /media/clip.mp4 -frames:v 1 /tmp/video/at_12.5.png
   ```
   Within a range, frame `n` is at about `start + (n - 1) / fps` seconds.
5. Open the PNGs with your image-viewing tool and look at them. To see many
   frames at once, tile them into a contact sheet (here 16 frames, 4 by 4):
   ```
   ffmpeg -hide_banner -v error -i /tmp/video/overview_%03d.png -vf "scale=480:-2,tile=4x4" /tmp/video/sheet_%02d.png
   ```
   Small text is hard to read on a sheet; open the single frame to read it.

## Notes

- Animated GIF and APNG files work with the same commands. ffmpeg cannot decode
  animated WebP.
- There is no speech recognition, so spoken audio cannot be transcribed. If the
  file has a subtitle stream, extract it with
  `ffmpeg -v error -i /media/clip.mp4 -map 0:s:0 /tmp/video/subs.srt`. To see
  when sound happens, draw the waveform:
  `ffmpeg -v error -i /media/clip.mp4 -filter_complex showwavespic=s=1600x200 -frames:v 1 /tmp/video/wave.png`.
- Keep every output under `/tmp/video`. Files written inside the repository
  become part of your change.
- `ffmpeg` and `ffprobe` are installed. If they are missing, say so; there is
  no network access to install them.
