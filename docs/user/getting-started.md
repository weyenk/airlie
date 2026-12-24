# Getting Started with Airlie

This guide walks you through your first 15 minutes with Airlie.

## What you'll need

- A Mac or Linux machine
- About 10 minutes
- An inference engine (OpenAI or Anthropic-compatible HTTP endpoint)

Don't have an inference engine yet? You can use:
- [omlx](https://github.com/ml-explore/mlx) for local Apple Silicon inference
- [llama.cpp](https://github.com/ggerganov/llama.cpp) server
- Any cloud API that speaks the OpenAI or Anthropic wire format

## Step 1: Install the tools (2 minutes)

```bash
brew install go-task uv node@26
```

These three tools do everything: `task` runs the build, `uv` manages Python, and `node` builds the web app.

## Step 2: Clone and setup (3 minutes)

```bash
git clone <your-airlie-repo>
cd airlie
task setup
```

This installs Python, all dependencies, and builds the web app. You never run `pip`, activate a venv, or install anything by hand.

## Step 3: Configure your engine (2 minutes)

Tell Airlie where your inference engine lives:

```bash
export AIRLIE_WORKFLOW_BASE_URL=https://your-engine.example.com/v1
export AIRLIE_WORKFLOW_API_KEY=your-key-here   # if needed
```

Or create `airlie.local.yaml` (this file is gitignored, safe for secrets):

```yaml
engines:
  workflow:
    kind: http
    base_url: https://your-engine.example.com/v1
    api_key: your-key-here
```

## Step 4: Verify (1 minute)

```bash
task doctor
```

You should see green checkmarks. If anything is red, the message tells you what's wrong.

Common issues:
- **"Engine not reachable"**: Check the URL and that your engine is running
- **"Wrong node version"**: The first `node` on your `PATH` must be node 26

## Step 5: Start the Studio (1 minute)

```bash
task serve
```

Open `http://127.0.0.1:8090` in your browser.

## Step 6: Sign in

The first time, create an admin invite link:

```bash
task auth:admin
```

This prints a URL. Open it in your browser to create your account with a passkey.

Then invite others:

```bash
task auth:invite
```

## Step 7: Try it out

### Ask a question in Chat

Go to the **Chat** tab and type:

```
What is airlie and what can it do?
```

The chat agent will answer using its prompt and the context it has.

### Explore the board

1. Go to the **Board** tab
2. Click **Create** → **Story**
3. Fill in a title like "Fix the login bug"
4. Open the card to see its acceptance criteria and comments

To run a workflow, you first need a configured workflow; production ships no workflow YAML files. See [core concepts](concepts.md#defining-your-own-workflow).

### Check the metrics

Go to the **Metrics** tab to see:
- Generation speed (tok/s)
- How many stories are in flight
- Fix rounds per layer

## What's next?

- **Read the [core concepts](README.md#core-concepts)** to understand roles, workflows, and topologies
- **Explore the [Studio tabs](README.md#using-the-studio)** in detail
- **Learn about [integrations](README.md#integrations)** with VS Code, Cursor, and other tools
- **Read the deep reference** at [`README.agents.md`](../../README.agents.md) for API routes and internals

## Tips

### Keep the Studio running in the background

```bash
task serve:launchd:install
```

This installs a launchd agent that keeps `task serve` alive. The log is at `~/.local/state/airlie/serve.log`.

### Use the phone app

Airlie is an installable web app (PWA). On iPhone:
1. Open the Studio URL in Safari
2. Tap Share → Add to Home Screen
3. Sign in with your passkey once

The app works offline (cached shell) and offers a reload when a new version is ready.

### Enable notifications

Add to `airlie.local.yaml`:

```yaml
notifications:
  contact: "mailto:you@example.com"
```

Restart `task serve`, then in the installed app, open the account menu → Notifications → Turn on.

You'll get push notifications when:
- A story is blocked
- A story is published for review
- Mockups are ready to pick

## Troubleshooting

### "task: command not found"

Install go-task: `brew install go-task`

### "node: command not found" or wrong version

Install node 26: `brew install node@26`

Then ensure it's first on your PATH. With nvm: `nvm use 26`

### "Engine not reachable"

1. Check that `AIRLIE_WORKFLOW_BASE_URL` is set correctly
2. Test the URL: `curl https://your-engine.example.com/v1/models`
3. Check that your engine is running and accessible

### Port 8090 already in use

Use a different port: `task serve -- --port 8091`

### Can't sign in

- Run `task auth:admin` to create a fresh invite link
- Passkeys are per-origin, so use the exact URL you signed up with
- Check that you're not in incognito/private mode

---

**You're all set!** Airlie is now running and ready to help you build things with AI agents.