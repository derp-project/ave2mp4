# ave2mp4

Turns Avigilon `.ave` security-camera exports into ordinary MP4 files. No Windows, no Avigilon
player. Works on a Mac.

Everything happens on your own computer: nothing is uploaded, and the original file is never changed.

## Install

You need Python 3.9 or newer and ffmpeg (`brew install ffmpeg`).

```sh
python3 -m venv ~/ave2mp4-env
~/ave2mp4-env/bin/pip install git+https://github.com/derp-project/ave2mp4.git
```

## Use

Unzip what you were sent, then:

```sh
~/ave2mp4-env/bin/ave2mp4 "export.ave"
```

The results go in a new folder next to the original, `export_converted`:

| File | What it is |
|---|---|
| `….quick.mp4` | The whole scene at reduced size. Ready within a few minutes. Start here. |
| `….full.mp4` | Full resolution. Takes roughly as long as the recording lasts. |
| `….streams.mkv` | Every stream exactly as recorded, for your own ffmpeg work. |
| `….integrity.txt` | What was checked, what wasn't, and any warnings. **Read this one.** |
| `….report.json` | The same in more detail: SHA-256 hashes, times in UTC, assumptions. |

`--no-full` skips the slow file. `--check` verifies the export and prints the findings without
converting anything.

## Working with the streams yourself

Some cameras send one picture as several tiles plus smaller copies of the whole scene, so
`streams.mkv` can hold many video tracks from a single camera. List them, then copy one out:

```sh
ffprobe export.streams.mkv
ffmpeg -i export.streams.mkv -map 0:v:1 -map 0:a -c:v copy -tag:v hvc1 -c:a aac one-stream.mp4
```

## What the warnings mean

- **Checksums.** The export stores a CRC-32C for each audio and video frame. A mismatch means the copy
  is damaged or altered. A match rules out accidental damage, **not** deliberate editing, because anyone can
  recompute a CRC.
- **Incomplete picture data.** Pieces of the picture were already missing when the checksums were
  written, so a file can pass every checksum and still have this. The times are listed. The file does
  not say why it happened.
- **Audio gaps.** The audio timestamps skip ahead. The gap is filled with silence to stay in sync.
- **Digital signature.** Not checked. Avigilon documents an "Authenticate Images" command in its own
  player; use it on the original `.ave`.

The converted files are viewing copies. Keep the original.

## Limits

- The format was worked out from a single real export (HEVC video, G.711 audio), not from Avigilon
  documentation. Exports from other camera models may use something new; the tool then stops and says
  so instead of guessing.
- Encrypted `.avk` exports are not supported.
- A file that was cut off is converted up to the damage, if at least one recording segment in it is complete.
- Times are the recorder's clock in UTC. The local time zone is not decoded.
- `full.mp4` is re-encoded. The video in `quick.mp4` and all of `streams.mkv` are not.

## Inside an `.ave` file

Curious how the format works, or have a file like this that nothing will open?
[This walkthrough](https://github.com/scottvr/vizbin/blob/main/docs/CASE-STUDY-VIDEO.md) takes an `.ave` export apart step by
step with [vizbin](https://github.com/scottvr/vizbin), and comes with a made-up export to practise on.

## Development

```sh
python3 tests/test_ave2mp4.py
```

The tests generate a synthetic `.ave` (grey tiles and a tone; needs an ffmpeg with libx265). Never commit
real footage; `.gitignore` blocks the usual file types.

## License

[MIT](LICENSE). ave2mp4 is an independent project. It is not affiliated with, endorsed by or supported by
Avigilon, whose name is used here only to say which files it reads.

## Acknowledgements

Made especially for Mary, with <insert some heart emoji I've no idea how to type>
