# Regenerate the Quickstart visuals

[The README](../../../README.md) uses the same [synthetic two-page sample](../../usage.md#make-a-synthetic-sample) in both routes. [The CLI transcript](cli.txt) records the commands, output and saved Markdown with trailing spaces trimmed. [The agent transcript](agent.txt) condenses a simulated skill exchange. [The VHS tape](workflow.tape) uses [the replay helper](replay.sh) to show the CLI transcript and create the sample Markdown for `cat`. The renderer needs no PDF, installed agent or provider credentials.

## Stage the optional tools

Use Linux x86-64 with a merged `/usr`, working unprivileged user namespaces, Bash and Bubblewrap 0.11.1. The following versions were used on Ubuntu 26.04. Stage the tools before going offline. Keep this directory dedicated to the renderer because the sandbox mounts it read-only.

| Component | Version | Staging location |
| --- | --- | --- |
| [Freeze](https://github.com/charmbracelet/freeze/releases/tag/v0.2.2) | 0.2.2 | Extract `freeze_0.2.2_Linux_x86_64.tar.gz` and put `freeze` in `bin/`. |
| [VHS](https://github.com/charmbracelet/vhs/releases/tag/v0.10.0) | 0.10.0 | Extract `vhs_0.10.0_Linux_x86_64.tar.gz` and put `vhs` in `bin/`. |
| [ttyd](https://github.com/tsl0922/ttyd/releases/tag/1.7.7) | 1.7.7 | Save `ttyd.x86_64` as executable `bin/ttyd`. |
| [FFmpeg and ffprobe](https://github.com/publicala/ffmpeg-static/releases/download/v7.0.2/ffmpeg-7.0.2-amd64-static.tar.xz) | 7.0.2-static | Extract the archive under `packages/`. Link `bin/ffmpeg` and `bin/ffprobe` to the executables via `../packages/ffmpeg-7.0.2-amd64-static/`. |
| [Chrome for Testing headless shell](https://storage.googleapis.com/chrome-for-testing-public/137.0.7151.119/linux64/chrome-headless-shell-linux64.zip) | 137.0.7151.119 | Extract the ZIP under `packages/`. Link `bin/chrome` to `../packages/chrome-headless-shell-linux64/chrome-headless-shell`. |
| [JetBrains Mono](https://packages.ubuntu.com/resolute/fonts-jetbrains-mono) | 2.304, Ubuntu package `2.304+ds-6` | Download with `apt-get download fonts-jetbrains-mono=2.304+ds-6`. Extract the `.deb` with `dpkg-deb -x` to `packages/fonts/`. |

Chrome and ttyd use the host's shared libraries. The `chrome` link lets VHS find the staged browser.

The pinned FFmpeg mirror contains the same John Van Sickle build used for the render. Verify SHA-256 `abda8d77ce8309141f83ab8edf0596834087c52467f6badf376a6a2a4c87cf67` before extracting.

## Render and check offline

From the repository root, run the [regeneration script](regenerate.sh) with the path to the staged tools directory.

```sh
sh docs/images/quickstart/regenerate.sh /path/to/render-tools
```

Bubblewrap gives each renderer a clean environment and temporary home. It mounts the staged tools, host `/usr`, and a temporary workspace containing these transcripts and scripts. The network namespace only has loopback so VHS can talk to its local terminal server. Chrome runs inside this outer sandbox. A successful run copies the three outputs back beside the sources.

Both renders use JetBrains Mono NL Regular at size 18 with 16 pixels of padding. The font keeps each character of the page markers visible. Freeze wraps at 80 columns and uses Dracula. VHS uses the matching background `#282a36` and foreground `#f8f8f2` with the dimensions and timing in the tape.

Open [the GIF](workflow.gif) and both PNGs ([CLI](cli.png), [agent](agent.png)). Check that the GIF plays through to the saved Markdown, the lines fit at README width, and both transcripts agree with the Quickstarts and the synthetic output. VHS records frames in real time, so compare playback and the final frame after regenerating.
