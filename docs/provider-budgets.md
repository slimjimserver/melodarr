# Outbound provider budgets

Budgets apply to live **server-side** requests from one Melodarr installation, after cache lookup. They are conservative application defaults, not guarantees about an upstream's current quota. There is no burst allowance. All web, worker and CLI processes using the same metadata cache database share admission, short in-flight leases and cooldowns. Distinct installations do not coordinate.

| Integration | Minimum spacing between starts | Covered requests |
| --- | ---: | --- |
| AnimeThemes | 2 seconds | GraphQL search, enrichment, detail and automation resolver; legacy operations are cache-only. |
| Public MusicBrainz | 1.1 seconds | JSON and XML to musicbrainz.org. Existing per-priority pacing still applies; no priority bypasses a public provider refusal. A private mirror retains its own configured interval and retry behavior. |
| ListenBrainz | 1.1 seconds | User validation, recommendations, Labs, batched recording counts and metadata. Honor exhausted quota/reset-in headers. |
| Last.fm | 1 second | Public and user-scoped calls share the limit, not their caches. HTTP-200 rate-limit errors are not cached. |
| Deezer | 0.5 seconds | Public API, including quota-error bodies, and the editorial page share one budget. |
| Apple Music | 1 second | US/Japan RSS album charts share a budget; the last good chart remains available on refresh failure. |
| Wikimedia | 1 second | Wikipedia and Wikidata share one budget. |
| Public Lidarr metadata | 1 second | api.lidarr.audio artist metadata, separate from the user's configured Lidarr installation. |
| Plex cloud | 0.5 seconds | PIN creation, polling, account and resource discovery on plex.tv; local media-server traffic is separate. |
| Artwork | 0.5 seconds | Separate budgets for Cover Art Archive (including its archive.org redirects) and other anonymous artist images. Each redirect hop counts. Cached images and private Plex images do not use a public slot. |
| Notifications | 0.5 seconds Web Push; 1 second SMTP | Each channel has its own budget. A local deferral returns the delivery lease without charging an attempt. A real provider refusal consumes the normal attempt budget. |

A 429 starts a 60-second cooldown without a usable server hint. Other transient HTTP errors (408, 425, 5xx) and connection timeouts start at 15 seconds. Consecutive failures double the wait up to 30 minutes; a longer valid `Retry-After` delay or HTTP date takes precedence. HTTP-200 AnimeThemes partial/error results never enter the cache; validation errors back off rather than repeatedly submitting the same broken query. Logs contain the provider/category, status, delay, and for schema errors only allowlisted field/argument identifiers, never arbitrary upstream error text or query variables. Positive cache entries survive errors. A cooldown does not sleep a request thread, visit another job to retry the API, or redirect browsers to a rate-limited image provider. The anime enrichment worker keeps its queue and defers the leased row without counting a shared outage as an item failure.

The state is small, contains no URLs or credentials, and survives worker restarts in the mounted metadata cache. A short serialized admission transaction never surrounds HTTP or a sleep. A crashed request lease expires after 60 seconds. Downloaded streams are paced at their HTTP headers; an interrupted body also triggers backoff. Calls to self-hosted Plex/Lidarr, local disk/index operations, and links or CDN images fetched by a user's **own browser** are not charged as server-side public API requests. These controls cannot prevent unrelated services sharing a public IP from using the same quota.

Sources: [AnimeThemes configurable GraphQL limit](https://github.com/AnimeThemes/animethemes-server-rust/blob/HEAD/src/config/graphql.rs) (a source default, not a statement of the live quota), [MusicBrainz rate limiting](https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting), [ListenBrainz headers](https://listenbrainz.readthedocs.io/en/latest/users/api/), [Last.fm API error codes](https://www.last.fm/api/errorcodes).

### AnimeThemes API compatibility

Live queries follow the [pinned Rust schema](https://github.com/AnimeThemes/animethemes-server-rust/tree/56d215034f9f215b06a80868d85924d54251e9bc/src/graphql). Search reads its bounded result page; detail, series membership, nested themes and staff are complete lists. Direct and credited member appearances are included and deduplicated. Only Performance/featured roles are treated as performers, matching the [upstream credits view](https://github.com/AnimeThemes/animethemes-web/blob/6e012b25fb13cffa5b2c34197a0b388978724b69/src/components/utils/Performances.tsx). The Romaji series name comes from its title; English/poster resolution still requires an exact member match.

Existing successful V1 query fingerprints and any necessary cached continuations are read locally until expiration. If any page is missing, the adapter issues at most one guarded current-schema request rather than retrying old operations. Forced artist refresh bypasses both raw caches; the ID-keyed resolver cache, queue, and provider cooldown survive the migration.
