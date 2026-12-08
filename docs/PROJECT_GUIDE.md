# Plant Bit Encoder: Project Guide

## 1. What the project does

This prototype encrypts text and encodes the encrypted bytes as movement in a
2D plant video:

```text
text
  -> UTF-8 bytes
  -> AES-256-GCM encryption
  -> encrypted bytes and bits
  -> groups of 8 bits
  -> one direction per leaf
  -> rendered frames
  -> lossless video
```

The eight leaves represent one byte at a time. The encoder writes one byte
state per second at 24 FPS. A separate decoder samples the stable frames,
classifies the leaf directions, rebuilds the payload, and decrypts it.

## 2. Technologies

- **Python** runs the command-line programs and connects the workflow.
- **OpenCV (`opencv-python`)** reads and writes video, loads PNGs, and performs
  affine image transforms.
- **NumPy** handles image arrays, alpha blending, median sampling, and template
  error calculations.
- **cryptography** supplies AES-256-GCM encryption and authentication.
- **FFV1 in AVI** stores the video losslessly so the small leaf tilts are
  preserved.

Install dependencies from the project root:

```powershell
python -m pip install -r requirements.txt
```

## 3. Plant layers and rendering

The renderer uses `plant_layers/`:

```text
plant_layers/
    stem.png
    leaves.json
    leaf_1_top_left.png
    ... seven more transparent leaf PNGs
```

`stem.png` contains the fixed stem and stalks. Each leaf PNG contains a
transparent leaf on the same canvas. `leaves.json` provides each leaf's ID,
filename, and pivot, which is the attachment point where the leaf meets its
stalk. `src/leaf_selector.py` loads and validates the artwork and metadata.

`src/leaf_transform.py` prepares the plant layers, rotates each leaf around
its pivot, and alpha-composites the result over the stationary stem. It uses
premultiplied alpha while transforming so transparent edges do not develop
dark halos. It does not erase the finished image or use segmentation or
inpainting.

The same renderer is reused by the decoder to generate the expected
counter-clockwise and clockwise images. This keeps the decoder's templates
consistent with the encoder's geometry, pivots, padding, and transforms.

## 4. Bit order and leaf directions

Encrypted bytes are read most-significant bit first:

| Bit in a byte | Leaf |
| --- | --- |
| First (most significant) | Leaf 1 |
| Second | Leaf 2 |
| Third | Leaf 3 |
| Fourth | Leaf 4 |
| Fifth | Leaf 5 |
| Sixth | Leaf 6 |
| Seventh | Leaf 7 |
| Eighth (least significant) | Leaf 8 |

`config/settings.py` sets `LEAF_TILT_DEGREES = 8`. With OpenCV's rotation
convention, a positive angle is counter-clockwise and a negative angle is
clockwise:

- **Bit 0:** counter-clockwise by 8 degrees.
- **Bit 1:** clockwise by 8 degrees.

## 5. Running the encoder

From the project directory, enter text in quotes:

```powershell
python src/main.py "HELLO"
```

If no text is supplied, the program uses `HELLO`. It:

1. Loads and validates the stem, leaf layers, and pivots.
2. Writes visual preview images for the plant and leaf directions.
3. Encrypts the UTF-8 text with a new random AES-256 key and 12-byte nonce.
4. Saves the key and nonce-prefixed encrypted payload in `output/`.
5. Converts every payload byte into eight MSB-first leaf bits.
6. Renders and writes the video as FFV1 in an AVI container.

There are 24 video frames per byte. For the first byte, 16 frames move from
neutral to the encoded position and the final 8 frames hold the encoded
position. For every later byte, 8 frames return to neutral, 8 frames move to
the new position, and the final 8 frames hold that position. The decoder
samples only those final hold frames; it does not sample the movement.

For `N` UTF-8 plaintext bytes, AES-GCM adds 12 nonce bytes and a 16-byte tag.
The payload therefore has `N + 28` byte states, and the video lasts `N + 28`
seconds. For example, `HELLO` produces 33 states and a 33-second video.
Visible character count can differ from UTF-8 byte count for non-ASCII text.

## 6. Encryption format and key warning

The saved encrypted payload has this format:

```text
12-byte nonce | ciphertext | 16-byte authentication tag
```

`output/encryption_key.bin` contains the raw 32-byte AES-256 key.
`output/encrypted_payload.bin` contains the nonce, ciphertext, and tag.

**Keep the key private.** Anyone with both the key and the video or payload
can recover the message. Each encoder run creates a new key and overwrites the
previous output key and payload. The decoder does not alter the encryption
format.

## 7. Decoding the video

Encoding and decoding are separate commands. After running the encoder, run
the decoder from the project folder to decode the video that is already saved
at the default path:

```powershell
python src/decode.py
```

By default, this reads `output\encoded_plant.avi` and
`output\encryption_key.bin`; it does not start the encoder or create another
video. It prints the recovered text and saves the recovered payload to
`output\decoded_payload.bin`.

To decode a different video, specify its path and the exact key that was used
to encode it:

```powershell
python src/decode.py --video "output\saved-video.avi" --key "output\saved-video-key.bin"
```

Optional arguments let you select the reference payload and recovered-payload
output:

```powershell
python src/decode.py `
  --video output/encoded_plant.avi `
  --key output/encryption_key.bin `
  --payload output/encrypted_payload.bin `
  --output output/decoded_payload.bin
```

The decoder reads the selected video and matching key; it does not need the original text or
`encrypted_payload.bin`. If the reference payload exists, the command compares
it with the recovered bytes and reports whether they match. It saves recovered
payload bytes to `output/decoded_payload.bin`, authenticates and decrypts
them, then prints the UTF-8 plaintext.

The encoder's default run replaces `output\encoded_plant.avi` and
`output\encryption_key.bin`. Keep a video's matching key if you plan to decode
that video after encoding something else.

### Decoder steps

1. **Validate video timing.** `src/video_reader.py` opens the video and checks
   that its FPS matches the encoder, its frame count is a multiple of 24, and
   it contains at least 28 byte states (enough for the nonce and GCM tag).
2. **Sample stable frames.** For each one-second block, the reader takes only
   the last `HOLD_FRAMES` frames (8 by default). A per-pixel median combines
   those frames, reducing isolated noise without mixing in transition frames.
3. **Prepare templates once.** `src/leaf_classifier.py` uses the existing
   `load_plant_layers()` and `prepare_plant_renderer()` functions. It renders
   the two expected directions for each leaf once, using the existing
   `render_plant_frame()` geometry and transform code. The templates and
   comparison masks are cached in the classifier for the whole decode run.
4. **Classify leaves independently.** At the configured 8-degree tilt, the
   leaf silhouettes do not overlap. For each leaf, the classifier compares
   the observed pixels in the union of the two rotated leaf masks against both
   templates. The lower mean squared error determines the bit. It calculates
   a confidence score and logs a warning if the two matches are too close.
5. **Rebuild the payload.** `src/decoder.py` converts the eight recovered bits
   back into each byte in MSB-first order, then joins the bytes.
6. **Authenticate and decrypt.** The first 12 bytes are the nonce; the rest
   contains ciphertext and the 16-byte GCM tag. AES-GCM verifies the tag
   before returning plaintext. A wrong key or corrupted video produces a
   clear authentication error rather than a traceback.
7. **Print and save results.** The command prints the decoded UTF-8 text and
   writes the recovered nonce-prefixed payload to `output/decoded_payload.bin`.

The current FFV1 AVI writer rounds odd frame dimensions down to even values
(the renderer canvas is 569 × 657, while the AVI is 568 × 656). The classifier
accounts for this one-pixel codec crop without resizing or shifting its
templates.

## 8. Source files and responsibilities

| File | Responsibility |
| --- | --- |
| `src/main.py` | Coordinates plant loading, preview creation, encryption, byte grouping, and video generation |
| `src/encoder.py` | Encrypts text, converts bytes to bits, groups bits, and maps bits to angles |
| `src/leaf_selector.py` | Loads and validates the transparent plant layers and JSON pivots |
| `src/leaf_transform.py` | Prepares layers, renders plant frames, and renders single-leaf decoder hypotheses |
| `src/video_generator.py` | Creates previews and the per-byte transition/hold video |
| `src/video_reader.py` | Validates video timing and yields median-combined stable state frames |
| `src/leaf_classifier.py` | Caches direction templates, classifies each leaf, and reports low confidence |
| `src/decoder.py` | Pure bit-to-byte conversion, payload splitting, AES-GCM decryption, and UTF-8 decoding |
| `src/decode.py` | Parses decoder command-line arguments and coordinates reading, classification, and decryption |
| `config/settings.py` | Stores paths, timing, leaf angle, AES sizes, and confidence threshold |
| `tests/test_layer_composition.py` | Tests the layer renderer across all 256 byte states |
| `tests/test_decoder.py` | Tests bit conversion, payload/authentication, templates, noise, and video round trips |

## 9. Configuration and output files

Decoder settings are in `config/settings.py`:

| Setting | Default | Meaning |
| --- | ---: | --- |
| `FPS` | 24 | Video frames per second |
| `HOLD_FRAMES` | 8 | Stable frames sampled at the end of each second |
| `LEAF_TILT_DEGREES` | 8 | Rotation used for bit directions and templates |
| `NONCE_SIZE` | 12 | AES-GCM nonce size in bytes |
| `TAG_SIZE` | 16 | AES-GCM authentication-tag size in bytes |
| `KEY_SIZE` | 32 | AES-256 key size in bytes |
| `MIN_PAYLOAD_SIZE` | 28 | Minimum number of byte states for nonce and tag |
| `BITS_PER_BYTE` | 8 | Bits classified for each payload byte |
| `LOW_CONFIDENCE_THRESHOLD` | 0.1 | Below this normalized template gap, emit a warning |
| `TEMPLATE_DIFFERENCE_THRESHOLD` | 2 | Minimum channel difference used to select informative template pixels |
| `VIDEO_FPS_TOLERANCE` | 0.01 | Allowed metadata deviation when checking video FPS |
| `DEFAULT_DECODE_VIDEO_PATH` | `output/encoded_plant.avi` | Default video to decode |
| `DEFAULT_DECODE_KEY_PATH` | `output/encryption_key.bin` | Default AES key file |
| `DECODED_PAYLOAD_PATH` | `output/decoded_payload.bin` | Default recovered-payload file |

The main generated files are:

| File | Contents |
| --- | --- |
| `output/encoded_plant.avi` | Encoded FFV1 video |
| `output/encryption_key.bin` | Raw AES-256 key; keep private |
| `output/encrypted_payload.bin` | Reference nonce, ciphertext, and tag from the encoder |
| `output/decoded_payload.bin` | Recovered payload written by the decoder |
| `output/debug_leaves.png` and `output/test_*.png` | Encoder preview images |

## 10. Tests and validation

Running the encoder or decoder does not automatically run unit tests. Run them
from the project root:

```powershell
python -m unittest discover -s tests -v
```

The decoder tests check:

- MSB-first conversion and nonce/ciphertext splitting.
- Correct classification of all 256 possible byte states.
- AES-GCM failures for a wrong key and a tampered payload.
- A short encrypted-text video round trip in a temporary directory.
- A clear error for a video whose frame count is not a multiple of FPS or has
  fewer than the minimum payload states.
- Correct classification after mild Gaussian pixel noise.
- Reference-payload mismatch counting.

The existing layer-composition tests continue to check pivot stability,
non-overlapping leaf silhouettes, white margins, and source-layer integrity.
Tests create temporary videos and do not replace the real `output/` files.

## 11. Limitations

- A decoder needs the correct AES key. Authentication will fail if the key or
  any recovered payload byte is wrong.
- Low-confidence warnings identify uncertain leaf classifications, but the
  current command does not implement automatic correction or error recovery.
- Lossless FFV1 preserves the small leaf tilts but creates large AVI files and
  may not play in every default media player.
- The raw key is stored as a file for this prototype. Keep it separate from
  the video when confidentiality matters.
