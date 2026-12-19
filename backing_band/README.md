# Backing Band

A browser jam room: play into the microphone and the band adds synthesized drums
and bass. The two-bar groove keeps a steady backbeat with lightly swung hats
and alternating kick pickups. Bass anchors chord changes on the root and uses
shorter notes, fifths, and an occasional major or minor third when the chord
holds. Audio stays on your device; no account, external assets, or installation
required.

## Try it

```sh
# From the repository root
python3 -m http.server 8080 --directory backing_band
# Open http://localhost:8080/
node --test backing_band/*.test.mjs
```

Wear headphones, choose **Start microphone**, allow access, and strum clean
major, minor, or seventh chords at a regular pulse. The drums start at the BPM you set
while the band listens for at least four attacks. If Auto locks to the wrong
pulse, tap four or more beats to set the tempo and align the beat to your taps,
or select **Manual / tap** and enter 55–200 BPM.
Increase listening sensitivity for quiet instruments; decrease it if room noise
triggers the meter or tempo. Bass rests if the chord is unclear.

**Try without a mic** feeds a 108 BPM C–Am–F–G progression into the same
analysis and accompaniment path. It's a synthetic feasibility demo, not a
benchmark for real instruments.

## How it works

Like [Jam Assistant](../jam_assistant), the detector folds spectrum energy into
12 pitch classes and compares that chroma with root-weighted chord templates.
This standalone version uses Web Audio FFT peaks in place of Meyda, with no
dependencies. Repeated confident frames stabilize the chord. Short-window
amplitude rises mark attacks. Auto favors stronger accents over quieter strums,
uses recent intervals to estimate BPM, and steers the next unscheduled beat
toward the player's pulse. During rests the band holds the last tempo. A
lookahead scheduler places drums and bass on the Web Audio clock; bass picks
up chord changes on the next scheduled beat. The microphone is never connected
to the speakers.

The MVP assumes one instrument and 4/4. Complex voicings, very legato playing,
room noise, and busy subdivisions can confuse the detector. The band pauses in
background tabs and starts a fresh bar when you return. Stop the microphone
session if you want the browser to release the mic while away.

## Deploy

Publish this directory as the root of a static HTTPS site. No build command is
needed. The repository's GitHub Pages workflow currently packages only the
NeoBand simulator, so merely merging this directory won't publish the band.
