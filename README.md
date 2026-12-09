# Voicecord Max
<a href="https://emoji.gg/emoji/4767-voice-event"><img src="https://cdn3.emoji.gg/emojis/4767-voice-event.png" width="64" height="64" alt="Voice_Event"></a>

Keeps **your own** Discord account online around the clock in a voice or stage channel. While it
is there, your profile shows the server icon, the channel name, the channel's status text, how
long the call has been going and a button that opens a link of your choice.

## Disclaimer

By using this code, you are automating your Discord Account. This is against Discord's Terms of
Service and Community Guidelines. If not used properly, your account(s) might get suspended or
terminated by Discord. I, the developer, is not responsible for any consequences that may arise
from the use of this code. Use this software at your own risk and responsibility. Learn more about
Discord's [Terms of Service](https://discord.com/terms) and
[Community Guidelines](https://discord.com/guidelines) here.

**DO NOT GIVE YOUR DISCORD TOKENS TO ANYONE.**

> [!WARNING]
> Giving your token to someone else will give them the ability to log into your account without the
> password or 2FA.

## What it does

| You asked for | How it is done |
| --- | --- |
| 24/7 in a voice channel | Reconnects and resumes the session by itself, then puts the account back in the channel. A watchdog checks every 20 seconds. |
| Stage channels | Works like a voice channel. The account joins as a listener and never asks to speak. |
| Keep the call while idle | There is no audio connection to time out. If Discord drops or moves the account, it goes back (`ON_MOVED=return`). |
| Online, Idle, Do Not Disturb | `STATUS=online\|idle\|dnd` at startup, `vc!status` any time. |
| Mute and deafen | `vc!mute`, `vc!deaf` and their opposites, or `SELF_MUTE` / `SELF_DEAF` at startup. |
| Change voice channel | `vc!join <channel>` from any chat. The choice survives a restart. |
| Rich presence | The title is the channel name, the first line is the channel status (the topic on a stage), the second line is the server, and the timer counts the call time. The large image is the server icon. A button under it opens a link you choose. |
| Webhook logs | Joins, leaves, rejoins, commands, warnings and crashes go to a Discord webhook as embeds. |
| Secure | The token comes from the environment only and is masked in every log line. Only your own messages can issue commands. See [Security](#security). |

## Quick start

You need Python 3.11 or newer.

```bash
python -m venv .venv && . .venv/bin/activate
pip install .                      # or, with uv: uv sync

cp .env.example .env
chmod 600 .env                     # the token lives in this file
$EDITOR .env                       # at least DISCORD_TOKEN and VOICE_CHANNEL_ID

voicecord-max --check              # signs in, looks at the channel, the webhook and the icon
voicecord-max                      # runs until you press Ctrl+C
```

`--check` prints one line per item (`[ OK ]`, `[FAIL]`, `[SKIP]`, `[WARN]`), never the token, and
exits with a non-zero code if something is wrong. Run it after every change to the settings.

To keep it running when you close the terminal, use [Docker](#running-it-24-7) or any process
manager of your choice.

## Settings

Everything is configured through environment variables. A `.env` file in the working directory is
read as well (`--env-file` picks another one); real environment variables win over the file. A
blank value means "use the default". `.env.example` lists every setting with comments.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DISCORD_TOKEN` | required | Token of your own account. |
| `VOICE_CHANNEL_ID` | none | Channel to stay in: an ID, a `<#mention>` or a channel link. Without it the account stays out of voice until you use `vc!join`. |
| `STATUS` | `online` | `online`, `idle` or `dnd`. `do-not-disturb`, `busy` and `away` work too. |
| `SELF_MUTE`, `SELF_DEAF` | `false` | Join muted or deafened. Deafened implies muted. |
| `PRESENCE_AFK` | `false` | Report the session as AFK. Leave it off: Discord can move AFK sessions to the server's AFK channel. |
| `ON_MOVED` | `return` | When someone moves the account: `return` goes back, `follow` stays where it was moved. |
| `YIELD_TO_OTHER_SESSIONS` | `true` | Step aside while another device of yours is in voice, and rejoin when it leaves. |
| `RPC_ENABLED` | `true` | Show the rich presence. |
| `RPC_ACTIVITY_TYPE` | `playing` | `playing`, `listening`, `watching` or `competing`. This is the verb in front of the title. |
| `COMMANDS_ENABLED` | `true` | Turn the chat commands on or off. |
| `COMMAND_PREFIX` | `vc!` | What a command message starts with. |
| `COMMAND_CHANNEL_IDS` | any chat | Comma separated chats where commands are accepted. |
| `COMMAND_DELETE_AFTER` | `5` | Seconds until an answered command message is deleted. `0` keeps it. |
| `WEBHOOK_URL` | none | Enables webhook logs, see [Webhook logs](#webhook-logs). |
| `WEBHOOK_LEVEL` | `INFO` | Lowest level sent to the webhook: `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `LOG_LEVEL` | `INFO` | Console log level. |
| `STATE_FILE` | `data/state.json` | Where choices made with commands are remembered. `off` disables it. |

A wrong value stops the program at startup with a message naming the variable (exit code 2).

## Chat commands

Type them in any chat of your own account. A direct message or a private channel is best, see
[Limits](#limits-and-what-is-not-verified). The command message is edited into the answer and
deleted a few seconds later.

| Command | Does |
| --- | --- |
| `vc!help` | Lists the commands. |
| `vc!info` | Where the account is and since when, mute and deafen, status, gateway ping and uptime. |
| `vc!mute [on\|off\|toggle]`, `vc!unmute` | Self-mute. |
| `vc!deaf [on\|off\|toggle]`, `vc!undeaf` | Self-deafen. Deafening also mutes, like the Discord app. |
| `vc!join [channel]` | Move to a voice or stage channel. The argument is an ID, a `#mention`, a channel link or, inside a server, part of a channel name. Without an argument it rejoins the current one. `move` and `switch` do the same. |
| `vc!leave` | Leave voice but stay online. `disconnect` does the same. |
| `vc!status [online\|idle\|dnd]` | Show or change the status. |
| `vc!refresh` | Reload the channel and server details used by the rich presence. |

Choices made with commands (channel, status, mute, deafen) are stored in the state file and kept
across restarts. If you change the starting values in the settings, the saved choices are
discarded so the new settings win.

## Rich presence

The profile shows the following while the account is in a call:

- **Title**: the channel name (`RPC_NAME`).
- **Details**: the channel's status text, or the topic of a stage (`RPC_DETAILS`). When there is
  none, it says "In a voice channel" or "In a stage channel".
- **State**: the server name (`RPC_STATE`).
- **Timer**: how long the call has lasted. It keeps counting through short reconnects and starts
  over after the account has been out of the channel for more than two minutes.
- **Large image**: the server icon.

Discord only lets an activity show a picture that belongs to an application, so the server icon
needs an application ID. The button is sent only together with that ID as well. This takes a
minute and costs nothing:

1. Open <https://discord.com/developers/applications> and create an application (any name).
2. Copy its **Application ID** from the General Information page.
3. Set it as `RPC_APPLICATION_ID`.

Without an ID everything else still works, only the icon and the button are left out (the log
says so once). `voicecord-max --check` tells you whether Discord accepted the icon and names the
button that will be sent.

Discord does not show you your own buttons, so look at your profile from another account to see
it. Some clients may not show buttons at all.

## Webhook logs

1. In Discord open the server settings, then Integrations, then Webhooks, and create a webhook in
   the channel that should receive the logs.
2. Copy its URL into `WEBHOOK_URL`.

Each event arrives as an embed with a color: green for success, blue for information, orange for
warnings and red for errors. Messages are grouped so a burst of events becomes one post, long text
is shortened, and if Discord throttles the webhook the sender waits and retries. If the webhook is
deleted the sender switches itself off and says so on the console. Tokens and the webhook secret
are masked before anything is sent.

## Running it 24/7

Docker keeps it running and restarts it after a crash or a reboot:

```bash
cp .env.example .env && chmod 600 .env && $EDITOR .env
docker compose up -d --build
docker compose logs -f
```

The compose file runs the container as an unprivileged user with a read-only filesystem and no
extra capabilities. Its only writable place is the `/data` volume, which holds the state file.
Settings come from `.env`; the file is never copied into the image.

If the token is rejected (changed password, revoked, typo) the program exits with code 3 and
Docker retries about once a minute until you fix `DISCORD_TOKEN` and run
`docker compose up -d` again. Any other host works the same way: set the variables, run
`python -m voicecord_max`, and let the host restart the process when it exits. Nothing listens on a
port.

Logging in from a hosting provider's address looks unusual to Discord and can trigger its
suspicious-login checks (a verification email, a captcha or a forced password reset). Run
`voicecord-max --check` on the host once, and watch your email and your Discord account before you
leave it unattended.

### On Railway

Railway finds the `Dockerfile` by itself. Give the service the same variables as `.env`
(shared project variables work, referenced as `${{shared.NAME}}`); it needs no port and no public
domain. Two things differ from Docker Compose:

- The container's filesystem is wiped on every deploy, so choices made with commands since the
  last deploy are forgotten and the account starts from the variables again. To keep them, attach
  a volume at `/data` and set `RAILWAY_RUN_UID=0` on the service: the image runs as an
  unprivileged user and Railway mounts volumes as root.
- Railway restarts a service that exits with an error up to ten times. A rejected token (exit
  code 3) therefore ends in a stopped service; fix `DISCORD_TOKEN` and deploy again.

## Security

- Never give your token to anyone. It lets them sign in as you without the password or 2FA.
- The token is read from the environment or the `.env` file only. It is never a command line
  argument, so it stays out of process lists and shell history.
- Inside the program it is wrapped so it prints as `**********`. Every log line, on the console
  and in the webhook, also passes through a filter that masks the token, the webhook secret and
  anything shaped like a Discord token.
- The program warns at startup if `.env` can be read by other users. Run `chmod 600 .env`.
- Commands are obeyed only for messages written by your own account, checked twice. Other people
  cannot steer the account, whatever prefix they guess. Commands run one at a time and a flood of
  them is dropped.
- Command answers never ping anybody.
- The state file holds only the channel ID, the status and the mute and deafen flags. It is
  created with owner-only permissions.
- The webhook URL is a secret too: anyone who has it can post in that channel.
- `.env` and `data/` are in `.gitignore` and `.dockerignore`.
- If you think the token leaked, change your Discord password. That invalidates every token of the
  account. Then put the new token in `DISCORD_TOKEN`.

## How it works

On start the program signs in to Discord's gateway with your token, as one more session of your
account, and announces your status and rich presence. When Discord reports the session ready, it
sends a voice state update that places the account in the channel. No audio is sent or received,
so there is no UDP connection to maintain and almost no load. Discord shows you in the channel for
as long as the session lives.

To stay there, it:

1. answers heartbeats and resumes the session after a dropped connection, or signs in again with a
   growing delay if Discord says the session is gone, and resends the voice state each time;
2. checks every 20 seconds that Discord still has the account in the right channel, and
   rejoins with a growing delay if it was disconnected, moved or kicked;
3. pauses automatic rejoining for 15 minutes if it was disrupted five times within ten minutes,
   so it cannot get into a fight with a moderator, and resumes at once on `vc!join`;
4. steps aside while another session of your account is in voice (your phone, for example), then
   returns shortly after that session leaves;
5. keeps retrying while Discord is unreachable.

A single worker applies presence changes, so the most recent change always wins and the server
icon lookup can never reorder updates. The icon is fetched once per icon and cached.

## Limits and what is not verified

- **Risk.** Discord's Terms of Service do not allow automating a user account, and it can change
  how this works at any time. The program keeps its footprint small (one gateway session like a
  browser tab, no audio connection, polite reconnects), which lowers the risk but does not remove
  it. Read the [disclaimer](#disclaimer).
- **Only tested against a local imitation of Discord.** The test suite runs the whole program
  against a fake gateway and REST server (`tests/fake_discord.py`), including disconnects, moved
  sessions, rejected tokens and webhook failures. It has not been run against the real service.
  Discord does not document user-account behavior, so details may differ. `voicecord-max --check`
  and the logs are the first places to look.
- **Commands in servers.** A user session may not receive every message of a large server (not
  checked against the real service). A direct message or a private channel is the safe choice
  for commands.
- **AFK channels.** If the server has an AFK channel and timeout, Discord may move an inactive
  session there. `ON_MOVED=return` (the default) brings it back.
- **Permissions.** The account needs permission to connect to the channel, and the channel must
  not be full. If Discord does not confirm a join, the log and the webhook say so and the
  program retries with a growing delay.
- **Stage channels.** The account joins as a listener. It never asks to speak.
- **The button.** It is sent the way user-account libraries send rich presence buttons. Discord
  does not document that, and it was only tried against the local imitation of Discord. If it does
  not appear, check `RPC_APPLICATION_ID` first and look from another account.
- **One account.** This is built for a single account and a single channel at a time.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `Configuration error: ...` and exit code 2 | The named variable has a wrong value. |
| `Token rejected` and exit code 3 | The token is wrong, expired or revoked. Changing the password invalidates it. |
| `Join not confirmed` in the log | No permission to connect, a full channel, or the wrong channel. Run `--check`. |
| No server icon | `RPC_APPLICATION_ID` is missing or Discord refused the image. `--check` shows which. |
| No button on the profile | You are looking at your own profile (Discord hides your buttons from you), `RPC_APPLICATION_ID` is missing, or `RPC_BUTTON_URL=off`. |
| Commands do nothing | Wrong prefix, `COMMANDS_ENABLED=false`, the chat is not in `COMMAND_CHANNEL_IDS`, or the message was not written by the account itself. Try a DM. |
| Account ends up in the AFK channel | Keep `PRESENCE_AFK=false`. With `ON_MOVED=return` it goes back by itself. |
| `Auto-rejoin paused` | Five forced disconnects within ten minutes. Fix the cause, or use `vc!join`. |

## Development

```bash
uv sync --extra dev
uv run pytest -q                   # the whole suite, against the fake Discord
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

| Module | Purpose |
| --- | --- |
| `config.py` | Settings from the environment, validation, the secret wrapper. |
| `gateway.py` | The Discord gateway connection: heartbeat, resume, reconnect. |
| `rest.py` | The HTTP client: retries and rate limits. |
| `voice.py` | Keeps the account in the channel: join, mute, deafen, watchdog. |
| `presence.py` | Status and rich presence. |
| `commands.py` | The owner-only chat commands. |
| `webhook.py`, `logging_setup.py`, `redact.py` | Webhook logs, console logging, secret masking. |
| `store.py` | The small state file. |
| `app.py`, `__main__.py` | Wiring, shutdown, `--check` and the command line. |

Exit codes: `0` clean stop, `1` unexpected error or a failed check, `2` bad configuration, `3`
token rejected.
