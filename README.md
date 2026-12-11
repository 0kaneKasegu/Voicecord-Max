# Voicecord Max

Keeps **your own** Discord account online around the clock in a voice or stage channel. While it
is there, your profile shows the server icon, the channel name, the channel's status text, how
long the call has been going and a button. While you are away it answers direct messages and
mentions for you.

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
| Keep the call while idle | There is no audio connection to time out. If Discord drops or moves the account, it goes back. |
| Mute and deafen | `vc!mute`, `vc!deaf` and their opposites. The choice survives a restart. |
| Change voice channel | `vc!join <channel>` from any chat. The choice survives a restart. |
| Rich presence | The title is the channel name, the first line is the channel status (the topic on a stage), the second line is the server, and the timer counts the call time. The large image is the server icon. A button sits under it. `vc!toggle rpc` switches it on and off, and the details reload by themselves every 2 minutes. |
| AFK auto-reply | `vc!afk set status: gone for a day` makes direct messages and mentions get an automatic answer until you `vc!afk clear`. `vc!toggle autoreply` switches the answering on and off. The answer is paced (a delay, a typing indicator, limits) so that Discord does not take it for spam. See [AFK auto-reply](#afk-auto-reply). |
| Webhook logs | Joins, leaves, rejoins, commands, AFK replies, warnings and crashes go to a Discord webhook as embeds, with an avatar and your name on every message. Voice disconnects and reconnect attempts are counted. It pings you when the account is disconnected from voice. |
| Stop and restart | `vc!stop` shuts the program down and `vc!restart` starts it again with a fresh connection to Discord, both from any chat. |
| Easy install | One command on Windows, macOS and Linux. It sets itself up and asks three questions. |
| Secure | The token comes from the environment only and is masked in every log line. Only your own messages can issue commands. See [Security](#security). |

## Quick start

You need **Python 3.11 or newer** and nothing else. Get it from
<https://www.python.org/downloads/> (on Windows, tick "Add python.exe to PATH" in the installer).

1. Download the project: `git clone https://github.com/0kaneKasegu/voicekeeper.git`, or on GitHub
   choose Code, then Download ZIP, and unpack it.
2. Open the project folder and start it:

| System | How |
| --- | --- |
| Windows | Double-click `start.bat`. |
| macOS, Linux | Run `./start.sh` in a terminal (or `sh start.sh`). |
| Anywhere else | Run `python run.py` (`python3 run.py` where `python` is not Python 3). |

The first start does everything. It creates a private `.venv` folder inside the project, installs
the two libraries it needs into it (this needs an internet connection), asks three questions (your
token, a voice channel, a webhook) and saves the answers in a `.env` file, then connects. Every
later start goes straight to connecting. Nothing is installed system-wide: delete the folder and it
is gone. Press Ctrl+C to stop it.

You can add these to any of the three commands:

```bash
python run.py --setup    # ask the three questions again and save the answers
python run.py --check    # sign in, look at the channel, the webhook and the icon, then exit
python run.py --version
```

`--check` prints one line per item (`[ OK ]`, `[FAIL]`, `[SKIP]`), never the token, and exits with
a non-zero code if something is wrong. Run it after every change to the settings.

Prefer pip? `pip install .` installs the same program as the `voicecord-max` command, which takes
the same options, reads `.env` from the folder you run it in, and asks the questions on the first
run just like `run.py`.

To keep it running when you close the terminal, use [Docker](#running-it-247) or any process
manager of your choice.

## How to get your Discord token

The token is the key your account uses to sign in, and Voicecord Max needs the token of **your
own** account. Look it up in a web browser on a computer (Chrome, Edge, Firefox, Brave); the
Discord phone apps do not have the developer tools used below.

1. Open <https://discord.com/app> in the browser and log in.
2. Open the developer tools: press `F12`, or `Ctrl`+`Shift`+`I` (`Cmd`+`Option`+`I` on a Mac).
3. Click the **Network** tab. If it is empty, reload the page with the tools still open.
4. Type `/api` in the filter box, then click a different channel or server in Discord so that
   requests show up in the list.
5. Click one of the requests (a `GET` or `POST` to `discord.com/api`; any will do) and open its
   **Headers** tab. Scroll to **Request Headers** and find the line `authorization`. If a request
   has no such line, click another one.
6. The long value after `authorization:` is your token. Right-click it and choose Copy value, or
   select it and copy it. It is one string of letters, digits, `.`, `-` and `_`, with no spaces.
7. Paste it when the setup asks for the token (what you type is hidden), or put it in the `.env`
   file after `DISCORD_TOKEN=`, without quotes.

Things to know:

- The steps only look at a request your browser made anyway. They run no code. Never paste code
  into the browser's console because somebody told you to: that is how accounts get stolen.
- The token is as powerful as your password and skips 2FA. Keep it in `.env` or in your host's
  variables only. Do not post it, commit it or put it in a screenshot. Voicecord Max never prints
  it.
- A token stops working when you change your password or Discord ends that session. The program
  then stops with `Token rejected` and exit code 3. Get a new token the same way.
- Use the token of the account that should stay in voice, not a bot token. A bot token will not
  work here.

## Settings

Three settings, and no others:

| Setting | Required | Meaning |
| --- | --- | --- |
| `DISCORD_TOKEN` | yes | The token of your own account. See [How to get your Discord token](#how-to-get-your-discord-token). |
| `VOICE_CHANNEL_ID` | no | The voice or stage channel to stay in: its ID, a `<#mention>` or a channel link. To copy an ID turn on Developer Mode (Settings, Advanced), then right-click the channel and choose Copy Channel ID. Empty: the account stays out of voice until you type `vc!join <channel>`. |
| `WEBHOOK_URL` | no | A Discord webhook that receives the logs, see [Webhook logs](#webhook-logs). Empty: no webhook logs. |

They are kept in the `.env` file next to `run.py`. The setup writes it for you. To do it by hand,
copy `.env.example` to `.env` and fill it in. Real environment variables win over the file, so on a
host with its own variables screen you can skip the file. `--env-file` picks another file. A wrong
value stops the program at startup with a message naming the setting (exit code 2).

Everything else is built in, and there is nothing to configure:

- The account always shows as online. There is no Online, Idle or Do Not Disturb choice.
- Mute and deafen start off. Chat commands are on, start with `vc!`, work in any chat of your
  account, and the command message is deleted 5 seconds after it was answered.
- The rich presence and the AFK auto-reply start on. The `vc!toggle` commands switch them.
- The webhook posts as "Voicecord Max" with a fixed avatar. The pacing of the AFK answers and the
  2-minute reload of the rich presence details are built in as well.
- If Discord moves the account to another channel it goes back. It steps aside while another
  device of yours is in voice and returns when that device leaves.
- What the commands change (channel, mute, deafen, rich presence, AFK and its auto-reply switch) is
  saved in `data/state.json` and kept across restarts. If you change `VOICE_CHANNEL_ID` in the
  settings, the saved choices are discarded at the next start so the new setting wins.

## Chat commands

Type them in any chat of your own account. A direct message or a private channel is best, see
[Limits](#limits-and-what-is-not-verified). The command message is edited into the answer and
deleted a few seconds later.

| Command | Does |
| --- | --- |
| `vc!help` | Lists the commands in groups: Voice, AFK, Switches, Status and Control. The list is also sent to the webhook, laid out the same way. |
| `vc!info` | Where the account is and since when, mute and deafen, rich presence, AFK, the disconnect counters, gateway ping and uptime. |
| `vc!mute [on\|off\|toggle]`, `vc!unmute` | Self-mute. |
| `vc!deaf [on\|off\|toggle]`, `vc!undeaf` | Self-deafen. Deafening also mutes, like the Discord app. |
| `vc!join [channel]` | Move to a voice or stage channel. The argument is an ID, a `#mention`, a channel link or, inside a server, part of a channel name. Without an argument it rejoins the current one. `move` and `switch` do the same. |
| `vc!leave` | Leave voice but stay online. `disconnect` does the same. |
| `vc!afk set status: <text>` | Go AFK with a note, for example `vc!afk set status: gone for a day`. |
| `vc!afk clear` | End AFK. Refused during the first 30 seconds after it was set. |
| `vc!afk` | Show whether AFK is on, and the note. |
| `vc!toggle rpc [on\|off]` | Switch the rich presence on or off. Without `on` or `off` it flips. `vc!rpc` does the same. |
| `vc!toggle autoreply [on\|off]` | Switch the AFK auto-reply on or off. Without `on` or `off` it flips. `vc!autoreply` does the same. |
| `vc!refresh` | Reload the channel and server details used by the rich presence right now. They also reload by themselves, see [Rich presence](#rich-presence). |
| `vc!restart` | Start again with a fresh connection to Discord. `vc!reboot` does the same. |
| `vc!stop` | Shut the program down: the account leaves voice and goes offline, and the program exits with code 0. `vc!shutdown` does the same. |

`vc!stop` and `vc!restart` answer first, then act. The answer replaces your command message, and
the webhook gets "Voicecord Max stopping" or "Voicecord Max restarting". A restart waits about 5
seconds and signs in again with the **same settings**: the voice channel, mute, deafen, rich
presence, AFK and the switches come back as they were, and the counters in the webhook keep
counting. A change in `.env` is only read when the program is started, so to apply one, use
`vc!stop` and start the program again (what that takes on Docker and Railway is in
[Running it 24/7](#running-it-247)).

## AFK auto-reply

`vc!afk set status: gone for a day` turns AFK on. From then on, anyone who sends you a **direct
message** or **mentions you** (in a server or a group chat) gets one automatic answer:

> I'm AFK: gone for a day (since 3 hours ago). This is an automatic reply.

Discord turns the time into a live "since ..." that is correct whenever it is read. The text after
`status:` can be up to 200 characters, and `status:` itself may be left out
(`vc!afk set gone for a day`). Without any text the answer is just "I'm AFK (since ...)."

`vc!afk clear` turns AFK off again, but not during the first **30 seconds** after it was set. In
that time it answers "AFK was set a moment ago; it can be cleared in N s." and AFK stays on. Setting
a new note restarts the 30 seconds.

`vc!toggle autoreply off` keeps AFK on but stops all answering, and `vc!toggle autoreply on` starts
it again. `vc!afk` shows both states. AFK, its note and the switch survive a restart.

The answer is paced like a person's, because Discord flags accounts that answer instantly, in bulk
or all at once. These safeguards are built in and cannot be loosened:

- **It does not answer at once.** The program waits 8 to 20 seconds, shows "typing..." for 2 to 5
  seconds more, and only then sends. If you write in that chat yourself in the meantime, the answer
  is dropped, and for 10 minutes after you wrote there it sends nothing to that chat.
- **Limits per person and per chat.** Each person gets at most one answer per hour. A server or
  group chat gets at most one answer every 15 minutes, whoever mentions you. Two answers are never
  less than 20 seconds apart.
- **Limits for the whole account.** At most 2 answers a minute, 10 an hour and 40 a day. Beyond
  that, messages are skipped, and the webhook tells you once in a while that the limit was reached.
- **Never a pile-up.** Only one answer per chat waits for its turn, and at most 5 chats at once. An
  answer that would go out more than 3 minutes after the message is dropped instead of sent late.
- **It backs off when Discord says no.** A rate limit, or an error that says the account may not
  send right now (not verified, direct messages opened too fast, sending disabled), pauses every
  automatic answer for 15 minutes and pings you in the webhook. The pause doubles each time it
  happens again without a good answer in between, up to 6 hours, and then ends by itself. A chat
  that refuses the answer (no permission, you were blocked) is left alone for an hour.
- **It goes to people only.** Never to bots, webhooks, system messages, message requests (the
  "message from a stranger" inbox) or other automatic replies. Every answer ends with "This is an
  automatic reply.", which is how two copies of this program recognise each other and never start a
  conversation.
- **A mention only counts when it names you.** `@everyone`, `@here` and role mentions do not, and
  neither does a message that pings everybody and happens to name you too. The answer never pings
  anybody.
- Your own messages never trigger it. While AFK is on, you can still use every command.

The text is the same for everybody on purpose: the limits above keep the volume down, and
rewording an automatic message to get past Discord's checks would be evasion. A new `vc!afk set`
starts afresh for everybody (each person may be answered again), but the limits for the whole
account and a pause that is running stay as they are. They also survive `vc!restart` and start from
zero only when the program itself is started again. `vc!afk` and `vc!info` show whether the
answers are paused.

Each answer is logged to the webhook ("AFK auto-reply sent") with a link to the message it
answered.

## Rich presence

The profile shows the following while the account is in a call:

- **Title**: the channel name.
- **Details**: the channel's status text, or the topic of a stage. When there is none, it says "In
  a voice channel" or "In a stage channel".
- **State**: the server name.
- **Timer**: how long the call has lasted. It keeps counting through short reconnects and starts
  over after the account has been out of the channel for more than two minutes.
- **Large image**: the server icon.
- **Button**: "Voicecord Max GitHub", which opens the project page,
  `https://github.com/0kaneKasegu/Voicecord-Max`.

**The details reload by themselves.** While the account is in the call, the program looks up the
channel name, the status text, the server name and the icon again every 2 minutes and sends them
to your profile, so nobody has to type `vc!refresh`. A rename of the channel or the server, a new
channel status or a new stage topic that Discord announces is applied at once. `vc!refresh` still
does the same whenever you want it.

`vc!toggle rpc off` removes all of this from the profile and `vc!toggle rpc on` brings it back.
The account stays in the call either way, and the choice survives a restart.

Discord only lets an activity show a picture and a button that belong to an application, so the
program carries one of its own. You do not have to create anything or enter an ID.

The button is fixed. Its label and its link are not settings: no variable, `.env` line, command or
saved file can change them. If they are edited in the source code, the program notices, logs a
warning and shows the activity without a button; it never shows a different one in its place. The
application ID and the button never appear in the webhook logs. `--check` tells you whether
Discord accepted the server icon.

Discord does not show you your own buttons, so look at your profile from another account to see
it. Some clients may not show buttons at all.

## Webhook logs

1. In Discord open the settings of the channel that should receive the logs, then Integrations,
   then Webhooks, and create a webhook.
2. Copy the webhook's URL into `WEBHOOK_URL` (the setup asks for it).

Each event arrives as an embed with a color: green for success, blue for information, orange for
warnings and red for errors. Every post carries the program's avatar and, above the title, your
name as "Owner: <name>" (your Discord display name, known from the moment the program has signed
in). Messages are grouped so a burst of events becomes one post, long text
is shortened, and if Discord throttles the webhook the sender waits and retries. If the webhook is
deleted the sender switches itself off and says so on the console. Tokens and the webhook secret
are masked before anything is sent.

**You are mentioned when something needs you.** These posts start with a ping to your account:

- the account was disconnected from voice (kicked, dropped, the channel closed, or Discord
  replaced the connection);
- the voice channel was deleted or the account lost access to it;
- automatic rejoining was paused after repeated forced disconnects;
- the program crashed, or Discord rejected the token, while the account was meant to be in voice.

Routine events (joins, commands, AFK replies, moves, a hand-over to another device of yours) never
ping. The ping can only reach you: `@everyone` and roles are never allowed. To get the
notification, create the webhook in a channel you can see and keep its notifications on for
mentions.

**Disconnects are counted.** The posts about the voice connection (disconnected, rejoining, joined
again, rejoining paused) carry the counters since the program started: "Voice disconnects", how
often the account was removed from the call, and "Reconnect attempts", how often the program tried
to get back in. When the connection to Discord itself is lost and opened again, that post carries
"Discord reconnects". The counters keep counting through `vc!restart` and start from 0 when the
program is started again. `vc!info` shows them too.

**`vc!help` answers in the webhook too.** The commands are posted there as feedback in five blocks,
one under the other (Voice, AFK, Switches, Status and Control), with every command on its own
line and a short description.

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

`vc!stop` ends the program with exit code 0, and with the supplied compose file Docker then starts
it again at once (the policy is `unless-stopped`), so there `vc!stop` acts like a restart of the
container. To make it final, change `restart: unless-stopped` to `restart: on-failure` in
`compose.yaml`: a clean stop then stays stopped, and a crash or a rejected token is still retried.
`docker compose stop` also stops it for good.

Logging in from a hosting provider's address looks unusual to Discord and can trigger its
suspicious-login checks (a verification email, a captcha or a forced password reset). Run
`--check` on the host once, and watch your email and your Discord account before you leave it
unattended.

### On Railway

Railway finds the `Dockerfile` by itself. Give the service the settings as variables
(`DISCORD_TOKEN`, and optionally `VOICE_CHANNEL_ID` and `WEBHOOK_URL`; shared project variables
work, referenced as `${{shared.NAME}}`); it needs no port and no public domain. Two things differ
from Docker Compose:

- The container's filesystem is wiped on every deploy, so choices made with commands since the
  last deploy (channel, mute, rich presence, AFK) are forgotten and the account starts from the
  settings again. To keep them, attach a volume at `/data` and set `RAILWAY_RUN_UID=0` on the
  service: the image runs as an unprivileged user and Railway mounts volumes as root.
- Railway restarts a service that exits with an error up to ten times. A rejected token (exit
  code 3) therefore ends in a stopped service; fix `DISCORD_TOKEN` and deploy again.
- `vc!stop` exits cleanly with code 0, which Railway does not restart, so the service stays
  stopped until you restart or redeploy it in the dashboard. `vc!restart` needs nothing from
  Railway: the program starts itself again.

## Security

- Never give your token to anyone. It lets them sign in as you without the password or 2FA.
- The token is read from the environment or the `.env` file only. It is never a command line
  argument, so it stays out of process lists and shell history. The setup hides what you type.
- The token is only ever sent to Discord's own addresses (`discord.com` and
  `gateway.discord.gg`). No setting points the program anywhere else.
- Inside the program it is wrapped so it prints as `**********`. Every log line, on the console
  and in the webhook, also passes through a filter that masks the token, the webhook secret and
  anything shaped like a Discord token.
- The setup saves `.env` readable by your user only, and the program warns at startup if `.env`
  can be read by other users on macOS or Linux. Run `chmod 600 .env`.
- Commands are obeyed only for messages written by your own account, checked twice. Other people
  cannot steer the account, whatever prefix they guess. Commands run one at a time and a flood of
  them is dropped.
- Command answers, AFK replies and webhook alerts never ping anybody but you.
- The state file holds only the channel ID, the mute and deafen flags, the rich presence and
  auto-reply switches and the AFK note. It is created with owner-only permissions.
- The webhook URL is a secret too: anyone who has it can post in that channel.
- `.env`, `.venv` and `data/` are in `.gitignore` and in `.dockerignore`.
- If you think the token leaked, change your Discord password. That invalidates every token of the
  account. Then put the new token in `DISCORD_TOKEN` (`--setup` does that).

## How it works

On start the program signs in to Discord's gateway with your token, as one more session of your
account, and announces that the account is online with its rich presence. When Discord reports the
session ready, it sends a voice state update that places the account in the channel. No audio is
sent or received, so there is no UDP connection to maintain and almost no load. Discord shows you
in the channel for as long as the session lives.

To stay there, it:

1. answers heartbeats and resumes the session after a dropped connection, or signs in again with a
   growing delay if Discord says the session is gone, and resends the voice state each time;
2. checks every 20 seconds that Discord still has the account in the right channel, and
   rejoins with a growing delay if it was disconnected, moved or kicked, pinging you in the webhook
   when that happens;
3. pauses automatic rejoining for 15 minutes if it was disrupted five times within ten minutes,
   so it cannot get into a fight with a moderator, and resumes at once on `vc!join`;
4. steps aside while another session of your account is in voice (your phone, for example), then
   returns shortly after that session leaves;
5. keeps retrying while Discord is unreachable.

Messages that arrive on the same connection are looked at twice: a message of yours that starts
with `vc!` is a command, and while AFK is on a direct message to you or a mention of you is
answered once, after a short pause and within the limits above.

A single worker applies presence changes, so the most recent change always wins and the server
icon lookup can never reorder updates. The icon is fetched once per icon and cached.

`run.py` only prepares the machine and then starts the program: it checks the Python version,
creates `.venv` if it is missing (or rebuilds it if it was copied from another computer),
installs the dependencies listed in `pyproject.toml` when they changed, and replaces itself with
`python -m voicecord_max`.

## Limits and what is not verified

- **Risk.** Discord's Terms of Service do not allow automating a user account, and it can change
  how this works at any time. The program keeps its footprint small (one gateway session like a
  browser tab, no audio connection, polite reconnects), which lowers the risk but does not remove
  it. Read the [disclaimer](#disclaimer).
- **Discord does not document user-account behavior.** The program connects the way Discord's
  web client does, so details can differ or change without notice. Signing in, joining a voice
  channel, `vc!help`, `vc!afk set` and an AFK answer to a direct message have been seen working
  on a real account. The pacing of the AFK answer (delay, typing indicator, limits, pauses), the
  counters, the automatic reload, `vc!stop` and `vc!restart` have not been seen on a real account
  yet, and commands in large servers and the button have not been checked as thoroughly.
  `--check` and the logs are the first places to look.
- **No guarantee against being flagged.** The pacing makes the answer look like a person's and keeps
  the volume low, but Discord does not publish what it counts as spam, and answering automatically
  is against its rules in the first place (see the [disclaimer](#disclaimer)). If Discord pushes
  back, the program pauses the answers by itself and pings you.
- **Windows and macOS.** The launcher and the code avoid anything specific to Linux, and the
  Windows-only parts have unit tests, but `start.bat` and `run.py` were not run on a real Windows
  or macOS computer.
- **Commands and AFK replies in servers.** A user session may not receive every message of a
  large server (not checked against the real service). A direct message or a private channel is
  the safe choice for commands, and direct messages are the most dependable way to be answered
  while AFK.
- **AFK channels.** If the server has an AFK voice channel and timeout, Discord may move an
  inactive session there. The program brings it back.
- **Permissions.** The account needs permission to connect to the channel, and the channel must
  not be full. If Discord does not confirm a join, the log and the webhook say so and the
  program retries with a growing delay.
- **Stage channels.** The account joins as a listener. It never asks to speak.
- **The button.** It is sent the way user-account libraries send rich presence buttons. Discord
  does not document that, and how it looks on a profile has not been checked. If it does not
  appear, look from another account.
- **One account.** This is built for a single account and a single channel at a time.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `Configuration error: ...` and exit code 2 | The named setting has a wrong value. Run `python run.py --setup`. |
| `Token rejected` and exit code 3 | The token is wrong, expired or revoked. Changing the password invalidates it. Get a new one, see [How to get your Discord token](#how-to-get-your-discord-token). |
| `Python 3.11 or newer is needed` | Install a newer Python from <https://www.python.org/downloads/>. On Windows tick "Add python.exe to PATH", then start again. |
| `Could not create the .venv folder` on Debian or Ubuntu | Run `sudo apt install python3-venv`, then start again. |
| `Could not install the dependencies` | No internet connection, or a proxy is in the way. Fix that and start again; if it keeps failing, delete the `.venv` folder first. |
| `Join not confirmed` in the log | No permission to connect, a full channel, or the wrong channel. Run `--check`. |
| No server icon | Discord refused the image. `--check` says so. |
| No button on the profile | You are looking at your own profile (Discord hides your buttons from you), the rich presence is off (`vc!toggle rpc on`), the client does not show buttons, or the button was edited in the source code (the log says so). |
| Commands do nothing | Wrong prefix (it is `vc!`), or the message was not written by the account itself. Try a direct message. |
| Nobody gets an AFK reply | AFK is off or the auto-reply is off, or the answers are paused after Discord pushed back (`vc!afk` shows all three). Or the message was neither a direct message nor a mention of you, that person was answered in the last hour (that server or group chat in the last 15 minutes), you wrote in that chat in the last 10 minutes, a limit was reached (2 a minute, 10 an hour, 40 a day), or the chat does not allow replies. The answer comes 10 to 25 seconds after the message on purpose. |
| The webhook says "AFK auto-reply paused" | Discord rate limited the answer or refused it for a reason that concerns the account. No answers go out for 15 minutes (longer if it happens again), then they start by themselves. |
| The program starts again after `vc!stop` | The host restarts it: Docker's `unless-stopped` policy does. See [Running it 24/7](#running-it-247). |
| `vc!afk clear` is refused | It is within 30 seconds of `vc!afk set`. The answer says how many seconds are left. |
| No ping in the webhook channel | You cannot see that channel, or it is muted for mentions. The embed is posted either way. |
| Account ends up in the server's AFK channel | Discord moved an inactive session. It goes back by itself. |
| `Auto-rejoin paused` | Five forced disconnects within ten minutes. Fix the cause, or use `vc!join`. |

## Upgrading from 1.x

Version 2 has three settings. Everything else became a built-in value, so an old `.env` or host
configuration keeps working, but most of it is now ignored without an error:

- Ignored: `STATUS`, `SELF_MUTE`, `SELF_DEAF`, `PRESENCE_AFK`, `ON_MOVED`,
  `YIELD_TO_OTHER_SESSIONS`, `RPC_ENABLED`, `RPC_APPLICATION_ID`, `RPC_BUTTON_LABEL`,
  `RPC_BUTTON_URL`, `RPC_ACTIVITY_TYPE`, `RPC_NAME`, `RPC_DETAILS`, `RPC_STATE`,
  `COMMANDS_ENABLED`, `COMMAND_PREFIX`, `COMMAND_CHANNEL_IDS`, `COMMAND_DELETE_AFTER`,
  `WEBHOOK_LEVEL`, `WEBHOOK_USERNAME`, `LOG_LEVEL` and `STATE_FILE`. You can delete them.
- `python run.py --setup` rewrites `.env` with only the three settings that are left. Other lines
  in that file are dropped.
- `vc!status` and the Online, Idle and Do Not Disturb choice are gone: the account always shows as
  online. A status saved in `data/state.json` is ignored.
- Start muted or deafened with `vc!mute` and `vc!deaf` instead of `SELF_MUTE` and `SELF_DEAF`; the
  choice is remembered. The same goes for `vc!toggle rpc` instead of `RPC_ENABLED`.
- You no longer create a Discord application or enter an application ID.
- Your saved `data/state.json` keeps working.

## Development

```bash
uv sync --extra dev
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

| Module | Purpose |
| --- | --- |
| `run.py`, `start.sh`, `start.bat` | The one-command start: environment, dependencies, launch. |
| `config.py` | The three settings, the built-in values, validation, the secret wrapper. |
| `wizard.py` | The first-run questions and the `.env` writer. |
| `gateway.py` | The Discord gateway connection: heartbeat, resume, reconnect. |
| `rest.py` | The HTTP client: retries and rate limits. |
| `voice.py` | Keeps the account in the channel: join, mute, deafen, watchdog. |
| `presence.py` | The online status and the rich presence. |
| `afk.py`, `throttle.py` | The AFK note and its automatic replies, and the pacing (delays, cooldowns, caps, pauses) that keeps them from looking like spam. |
| `commands.py` | The owner-only chat commands. |
| `webhook.py`, `logging_setup.py`, `redact.py` | Webhook logs, console logging, secret masking. |
| `store.py` | The small state file. |
| `models.py`, `identity.py`, `utils.py` | Plain data objects, Discord's addresses and how the client introduces itself, small helpers. |
| `app.py`, `__main__.py` | Wiring, shutdown, `--check` and the command line. |

The built-in values (application, timings, AFK limits) are the constants and dataclass defaults
in `voicecord_max/config.py`. Exit codes: `0` clean stop, `1` unexpected error or a failed
check, `2` bad configuration, `3` token rejected.
