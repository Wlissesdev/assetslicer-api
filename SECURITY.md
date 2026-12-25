# AssetSlicer API — security baseline

## Request limits
- Only valid PNG/JPEG headers are accepted.
- Upload size is limited to 10 MiB.
- Dimensions are checked before decode: maximum 8192×8192 and 16 million pixels.
- Grid is bounded to 32×32 and 256 cells total.
- Tolerance, erosion and padding are bounded.
- Prefix is reduced to safe filename characters.
- ZIP output is limited to 50 MiB.
- At most two CPU-bound image operations run concurrently in one process.
- Per-IP rate limit is in-memory (12 requests per minute); it is not distributed and resets on restart.

## CORS and deployment
- CORS uses exact origins from ASSETSLICER_ALLOWED_ORIGINS.
- The default only allows local development origins.
- Set the exact public frontend origin before using the API from another website.
- Do not use wildcard CORS with private/customer images.
- Place the API behind HTTPS and an appropriate platform rate limiter if it is exposed publicly.
- Run multiple instances only with a shared rate-limiting layer; the in-process bucket is best-effort.

## Data handling
- Images are decoded and processed in memory.
- The API does not persist uploaded source images.
- Do not log image bytes or customer content.
- Consider the generated ZIP and output images as user data.

These controls reduce resource abuse; they do not replace a WAF, distributed rate limiting or an external security review.
