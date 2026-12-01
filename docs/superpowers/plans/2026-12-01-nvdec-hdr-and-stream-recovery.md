# NVDEC HDR and stream recovery

Objective: eliminate avoidable frame loss/reference damage and display HDR
from the Mac through NVDEC on Windows, including after resizing.

## Design

Keep the existing shared HEVC decoder and wgpu D3D12 renderer. The RTX 4090
probe confirms that its native surface supports `rgba16float`; on Windows
DXGI this is linear scRGB. Preserve high-bit-depth YUV and FFmpeg range,
matrix, transfer and primaries metadata. Convert PQ/HLG to linear light and
the source primaries to Rec.709 before writing the FP16 surface. Keep SDR
rendering unchanged when HDR is disabled. Report actual stream properties,
rather than equating an HDR request or CUDA binding with HDR delivery.

For transport, use bounded repair of reordered RTP before discarding frames;
preserve source ordering during startup rather than interleaving per-tile
list indices. Do not restart healthy video on unchanged layout reports.

## Work and verification

- [x] Cover HEVC RTP reorder, late fragments, missing markers and timeout
  recovery with regression tests. Preserve the existing AVC behavior.
- [x] Preserve burst timestamp/decode ordering with unequal tile counts and
  RTP sequence/timestamp wrap tests; retain ordering in software fallback.
- [x] Extend TileFrame/extraction with bit depth and color metadata. Test
  actual PyAV 8/10-bit frames, padded strides and full/limited range.
- [x] Add tested PQ/HLG/gamut transforms and FP16 GPU uploads. Validate
  real GPU shader output against known reference values, including highlights
  above SDR white, neutral chroma and SDR fallback.
- [x] Select a verified FP16 D3D12 surface for HDR; preserve the HDR request
  on resize. Test negotiation and actual CUDA high-bit-depth decode.
- [x] Run focused and full repository checks; inspect a live Mac session
  if available. HDR request, decoded HDR metadata and FP16 presentation
  must all be verified before claiming end-to-end completion.

## Evidence and decisions

- Existing changes prevent a same-size layout notification from restarting
  video while the decoder is producing frames. Wake and resize tests pass.
- Hidden Windows probe: D3D12 RTX 4090 supports and configures rgba16float.
- Source shows HEVC bypasses the existing AVC RTP repair window, so a marker
  arriving before an earlier fragment causes an avoidable drop.
- Full suite has pre-existing Windows failures in Linux-only tests and an
  obsolete 64x64 expectation for the packaged 160x160 probe sample.
- Review found cross-SSRC repair ordering and markerless-parameter interactions;
  both now have regressions and fixes, including live markerless parameters.
- NVDEC's actual high-bit-depth download format is yuv444p10msble. Real CUDA
  lossless-encode/decode test confirms precision and PQ metadata preservation.
- Media offer F5.f9 was SDR-only (1); HDR needs mode 3 too (bitmap 9).
  Live Mac trial with that correction: PQ, 10-bit, Display P3; 4914 tile
  frames in 30 seconds; zero observed RTP gaps/missing-reference events.
- Actual desktop trial configured FP16 D3D12 and rendered the live PQ stream.
- User reported a dim image. Read-only Windows queries showed SDR white at
  480 and 240 nits on the two monitors. Added per-monitor white adaptation
  and --hdr-white-nits override; GPU and cursor brightness tests pass, and
  the user confirmed the updated preview's brightness looks right.
- Initial live HDR resize to both 2094x1178 and aligned 2048x1152 acknowledged the
  layout but stopped RTP. Reordering the post-layout offer before its single
  refresh did not resolve this; subsequent receiver diagnostics identified
  and resolved the cause below.
- Root cause confirmed by new receiver diagnostics: Windows recvfrom raised
  WinError 10054 when the Mac briefly closed its UDP ports during reconfiguration.
  Both drain threads silently exited, although Mac transport statistics showed
  continued encoding/transmission. Continue receiving on that specific transient
  UDP error; keep fatal socket failures visible and terminating.
- Live retest passed at 2094x1178: all four tiles retained CUDA 10-bit PQ before
  and after resize, with zero observed packet gaps and UDP/decode queue drops.
  The earlier unsuccessful offer-order experiment was reverted.
- Final GPU-enabled full suite: 240 passed, 3 skipped, 11 subtests passed;
  the same 3 pre-existing Windows/sample failures remain.
- Final suite with those three known failures deselected and fatal socket-error
  regressions added: 242 passed, 3 skipped, 11 subtests passed. Actual desktop
  resize also passed: FP16 D3D12, 480-nit white, all four 10-bit PQ bands at
  2094x1178, CUDA decode, final full-canvas UV scale (1,1), clean auto-close.
- Review found no blocker in UDP recovery or per-monitor white querying.
  White adaptation intentionally applies exposure gain to HDR highlights too;
  README documents --hdr-white-nits 80 for absolute PQ luminance.
