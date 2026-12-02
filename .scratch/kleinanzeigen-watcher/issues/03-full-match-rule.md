# 03: Full match rule

**What to build:** I can express exactly which listings I want per search: `all` (every term), `any` (at least one term), `none` (excluding terms), optional `regex`, optional `price` min/max, and optional `private_only`. Matching is case-insensitive over title + full description. Every part is optional; an empty rule matches everything. Listings without a numeric price ("VB" only, "Zu verschenken") are not excluded by the price filter. Sponsored (TOP) listings go through the same rule as any other.

**Blocked by:** 01

**Status:** done

- [x] Each rule part verified through the primary seam (`run_cycle` + fixtures + varying config): included vs excluded listings
- [x] Case-insensitivity verified
- [x] Price min/max boundaries; non-numeric price passes
- [x] `private_only` excludes the commercial-seller fixture
- [x] TOP listing is matched like a normal one
- [x] Empty/absent rule matches every listing
