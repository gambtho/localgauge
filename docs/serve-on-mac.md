# Serve on a Mac, run tasks on Linux

Localgauge's normal task sandbox needs Linux. You can still measure a model on your Mac: the Mac runs the model server, and a Linux machine runs Localgauge and sends requests to it through an SSH tunnel.

If you only have a Mac, you can try the weaker, [experimental macOS sandbox](run-on-mac.md). For this page you need a Linux machine as well. An old PC, a Windows PC with WSL2 or a small rented server will do. It runs the coding agent and the tests, not the model, so it doesn't need a GPU. Task prompts, code and the model's replies pass between the two machines, so use a Linux machine you trust.

In the commands below, replace these placeholders:

- `<mac>`: your Mac's SSH address, such as `you@my-mac.local`
- `<linux>`: the Linux machine's SSH address
- `<model>`: the Hugging Face repository and quantization to serve, such as `Qwen/Qwen3-8B-GGUF:Q4_K_M`
- `my-mac`: a label you choose for the Mac; it doesn't have to be its network name

## 1. Start the server on the Mac

Create a key once. Only programs that send it can use the model:

```bash
(umask 077 && openssl rand -hex 32 > ~/.localgauge-key)
```

Start the server so that it listens only on the Mac itself (`127.0.0.1`) and asks for the key. This uses llama.cpp, which you can [download](https://github.com/ggml-org/llama.cpp/releases) or [build](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md). If your build has no `llama` command, use `llama-server` in place of `llama serve`:

```bash
llama serve -hf <model> --ctx-size 32768 --parallel 1 --jinja \
  --host 127.0.0.1 --port 8080 --api-key-file ~/.localgauge-key
```

Choose a model and context size that fit the Mac's memory. The [M6 Mac mini page](mac-mini.md) shows what fit in 24 GB. Another OpenAI-compatible server works too, if it can listen on `127.0.0.1` and require a key.

Leave the server running and keep the Mac awake; if it sleeps, the tunnel drops. Running `caffeinate -i` in another Terminal window prevents idle sleep.

## 2. Open the tunnel

The tunnel makes the Mac's port 8080 appear as port 18080 on the Linux machine. Use one of these two ways.

**From Linux to the Mac.** On the Mac, turn on **System Settings > General > Sharing > Remote Login**. You do this once, and it needs an administrator. Then, on the Linux machine:

```bash
ssh -N -L 18080:127.0.0.1:8080 <mac>
```

**From the Mac to Linux.** Use this if you don't want to turn on Remote Login, or if the Linux machine can't reach the Mac, as with most rented servers. The Linux machine must accept SSH logins. On the Mac:

```bash
ssh -N -R 18080:127.0.0.1:8080 <linux>
```

With WSL2, the first way is usually simpler, because other computers can't reach an SSH server inside WSL2 by default.

Either command prints nothing and keeps running. Leave it open while tasks run. Then check the tunnel from another terminal on the Linux machine:

```bash
curl -s http://127.0.0.1:18080/health
```

llama.cpp answers `{"status":"ok"}` once the model has loaded. This one check works without the key.

### Why not use the Mac's network address?

Localgauge won't send a key over plain HTTP to another machine's address, such as `http://my-mac.local:8080/v1`. Anyone who can watch that network could read the key and the prompts. It stops with `API keys require HTTPS for non-loopback benchmark endpoints`. The tunnel encrypts the traffic, and Localgauge talks only to `127.0.0.1`. Don't remove the key to get around this: then anyone on the network could use the server.

## 3. Set up Localgauge on Linux

On the Linux machine, install the [prerequisites](getting-started.md#prerequisites), except for llama.cpp, and [clone the repository](getting-started.md#clone-the-repository). Run the remaining commands from the `localgauge` folder.

Put the key in an environment variable. With Remote Login on, read it from the Mac:

```bash
export MAC_SERVER_KEY="$(ssh <mac> cat .localgauge-key)"
```

Otherwise run this, paste the contents of the Mac's `~/.localgauge-key` and press Enter. The key isn't shown:

```bash
read -rs MAC_SERVER_KEY && export MAC_SERVER_KEY
```

If you also use this Linux machine with another model server, keep the Mac's settings in a separate file. Run this now, and in every shell where you use the Mac:

```bash
export LOCALGAUGE_CONFIG=~/.config/localgauge/my-mac.json
```

Then check the setup and save it:

```bash
./localgauge doctor --write \
  --base-url http://127.0.0.1:18080/v1 \
  --api-key-env MAC_SERVER_KEY \
  --machine-id my-mac
```

`--machine-id` is the label for the Mac. Without it, `doctor` suggests a label from the Linux machine's own GPU or CPU, and the Mac's results are filed under the wrong computer.

`doctor` saves the variable's name, never the key. If it can't read the context size from your server, add `--context-window N` with the size the server was started with.

## 4. Run a task

```bash
python3 -m evals.run_task --attempts 1
```

It uses the saved address, key variable and label, and prints the paths of the results. `python3 -m evals.run_suite` runs the ten-task suite the same way. [Getting started](getting-started.md#2-run-one-quick-task) explains both commands and how to read the output.

To run without saved settings, pass the same values as flags:

```bash
python3 -m evals.run_suite --attempts 1 \
  --base-url http://127.0.0.1:18080/v1 \
  --api-key-env MAC_SERVER_KEY \
  --machine-id my-mac
```

The viewer's Bench page uses the saved address and key variable too. Start `./localgauge serve` in a shell where `MAC_SERVER_KEY` is set. If you open the viewer to your network with `--host`, it doesn't use the key.

After a reboot, start the server and the tunnel again. In each new Linux shell, set `MAC_SERVER_KEY` again.

For rented hosts and scripted speed, memory and coding runs, see [Remote endpoint benchmarking](remote-benchmarking.md).
