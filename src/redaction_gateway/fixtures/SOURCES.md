# Fixture sources

Ten spoken clips, each with exactly one planted sensitive value. They are the leak test's input and the
mock Velma's script.

| File | Source |
| - | - |
| `audio/*.mp3`, `manifest.json` | A 10-clip slice (the first clip per category with a distinctive value) of [`modulate-ai/VoicePII-Bench-EN`](https://github.com/modulate-ai/VoicePII-Bench-EN): `pii_phi_voice_benchmark_dataset.csv` and `audio_en/`. Synthetic speech (Kokoro and Chatterbox voices), 6.9 to 11.3 s each, 91 s in total |
| `silence-100ms.mp3` | 100 ms of silence, 24 kHz mono, 32 kbps. The mock Velma repeats it to stand in for redacted audio |

The dataset and audio are licensed **CC-BY-4.0** by Modulate (Raquel B. Harrison and Rachel Manzelli). This is a
subset, unmodified. `manifest.json` adds `head_sha256`, the SHA-256 of each file's first 4096 bytes, which is how
the mock recognises a clip.

| Clip | Category | Entity class | Planted value |
| - | - | - | - |
| `PLN-01` | Employment Data | Professional License Number | `RN-448291` |
| `A-04` | Full Name | Aliases | `Big Jules` |
| `AB-03` | Financial Data | Account balances | `$18,340.22` |
| `ADLN-02` | Identification Numbers | AU Driver's license Number | `1928374` |
| `ARC-01` | Security & Verification | Account Recovery Code | `RC-8827-4491` |
| `BI-01` | Insurance | Beneficiary info | `my spouse, Anna Kowalski` |
| `BT-01` | Health Data | Blood Type | `O negative` |
| `C-02` | Contact Information | Country | `Germany` |
| `CH-01` | General Information | Criminal History | `a misdemeanor DUI` |
| `DI-01` | Digital identifiers | Device IDs | `IMEI-359872104928371` |

Studio-quality synthetic speech does not represent phone audio or real accents and noise. Do not read the leak
test as a measure of redaction accuracy.
