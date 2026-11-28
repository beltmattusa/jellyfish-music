# jellyfish-music

Colors your Jellyfish Lighting from the album art of whatever's playing on a Sonos room. Each new track shifts the house to that cover's colors. When the music stops for 90 seconds, or the time window ends, the lights go back to what was on before.

With the default `fun` style it also looks up each song's tempo (Deezer's free public API) and picks patterns to match: slow songs get slow fades, mid-tempo songs get chases and sequences, fast songs get quick chases and stackers. Speed follows the BPM, and it switches to a different pattern every 20 seconds, alternating direction. It can't follow the exact beat; Sonos doesn't share the audio. Some ballads are listed at double their real tempo; turn up `MUSIC_PACE` if things feel too busy.

It follows the room's group, so if the room is grouped with others it tracks whatever the group is playing. TV audio and anything without album art is ignored.

## Sharing the lights

Before every change, it checks that the controller is still running the last pattern it sent. If something else took over, such as a [jellyfish-gameday](https://github.com/beltmattusa/jellyfish-gameday) touchdown, the Jellyfish app, or a schedule, it stands aside. When its pattern comes back (gameday puts back whatever was on before the celebration), it picks up again.

If the music stops while something else has the lights, it leaves them alone instead of restoring its own snapshot. So if you switch patterns in the Jellyfish app mid-song, your choice sticks.

## Set up

```bash
cp .env.example .env
```

Edit `.env`: at least `JF_HOST` (your controller's IP; reserve it in your router) and `SONOS_ROOM`.

### Synology (Container Manager)

1. Copy this folder to the NAS, e.g. `/volume1/docker/jellyfish-music`, including your `.env`.
2. **Container Manager → Project → Create**
   - Project name: `jellyfish-music`
   - Path: the folder above
   - Source: **Use existing docker-compose.yml**
3. **Build/Start**, then check the container's **Log** tab. You should see `Following Sonos room '<room>'`.

Or over SSH:

```bash
cd /volume1/docker/jellyfish-music
sudo docker compose up -d --build
sudo docker logs -f jellyfish-music
```

The container uses host networking so it can discover Sonos speakers (they announce themselves by multicast, which Docker's default network blocks). Reserve the speaker IPs in your router too.

After changing `.env`: **Project → Action → Build** (or `docker compose up -d --build`).

## Try it

```bash
# List Sonos rooms (put one in SONOS_ROOM)
sudo docker exec jellyfish-music python music.py rooms

# Color the house from what's playing right now, 20s, then put it back
sudo docker exec jellyfish-music python music.py test

# Show what each zone is running right now
sudo docker exec jellyfish-music python music.py state
```

## Settings (`.env`)

| Variable | Default | What it does |
|---|---|---|
| `JF_HOST` | 192.168.1.50 | Controller IP |
| `ZONES` | *(all)* | Comma-separated zone names, e.g. `Front,Garage` |
| `SONOS_ROOM` | *(required)* | Room to follow, as named in the Sonos app |
| `SONOS_IP` | *(blank)* | Use this speaker IP instead of discovery |
| `MUSIC_START` / `MUSIC_END` | 17:00 / 23:00 | Only sync within this window (can wrap past midnight) |
| `MUSIC_IDLE_SECONDS` | 90 | Music stopped this long -> restore the lights |
| `MUSIC_STYLE` | fun | `fun` (tempo-matched, rotating patterns), `drift` slow blend, `chase`, or `solid` |
| `MUSIC_ROTATE_SECONDS` | 20 | `fun`: switch patterns this often |
| `MUSIC_PACE` | 1.0 | `fun`: higher = calmer, lower = wilder |
| `MUSIC_SPEED` | 20 | `drift`/`chase`/`solid` speed, 1 = fastest |
| `MUSIC_COLORS` | 4 | Max colors pulled from each cover |
| `BRIGHTNESS` | 100 | Brightness (%) |
| `RESTORE_PATTERN` | previous | When music stops: `previous`, `off`, or a saved pattern |
| `YIELD_CHECK_SECONDS` | 10 | While something else has the lights, check this often for them to come back |
| `TZ` | America/Chicago | Your time zone |

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r app/requirements.txt pytest ruff
ruff check app tests
pytest -q
```

`app/jellyfish.py` (the controller client) is shared with jellyfish-gameday. If you change it here, copy it there too.

### GitHub Actions

`.github/workflows/ci.yml` lints and tests every push and pull request. On `main` (and `v*` tags) it also builds the Docker image for both Intel/AMD and ARM, and pushes it to GitHub Container Registry as `ghcr.io/beltmattusa/jellyfish-music`.

To run that image instead of building on the NAS, swap `build: .` for the `image:` line in `docker-compose.yml`. New GitHub packages start out private, so either make it public (the package's **Package settings** on GitHub) or run `docker login ghcr.io` on the NAS with a token that has `read:packages`.

## Notes

- Tempo comes from Deezer's public API (no key). If a song isn't found, it uses mid-tempo patterns.
