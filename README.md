# Task Center for Orca

English · [简体中文](README.zh-CN.md)

![Three conversation cards with a checkmark and an attention badge](assets/cover.jpg)

Find the agent waiting for your decision, then review the work that came back. Task Center groups your Orca conversations by topic in the sidebar and in a browser. Open a card to compare your last message, the current activity, and the agent’s latest reply.

## Install v0.2.0

On macOS, install Orca 1.4.246 or later, Git and Python 3.10+. Run the following command. Orca prints the permissions and a version-specific approval command. Review the source and permissions before running that command.

```sh
orca plugin install zhiyzheng/orca-task-center@v0.2.0
```

Start the companion service in a separate terminal. Skip this step if Task Center already runs on port 8765.

```sh
git clone --branch v0.2.0 --depth 1 https://github.com/zhiyzheng/orca-task-center.git
cd orca-task-center
python3 -m task_center serve
```

Leave the terminal open. The service listens on loopback and reads conversations and items from local and paired environments through the Orca CLI every 120 seconds. Model summaries are off by default. Other local processes can access this endpoint. Press Ctrl+C to stop the service and uninstall the panel in Orca’s plugin settings. The cache remains in `~/Library/Application Support/orca-task-center`.

## Open your dashboard

The local Task Center service serves the web dashboard and supplies data to the Orca panel. **Installing the panel alone does not start the web service.** The steps below apply to a machine that already has both components configured.

1. Open the [local dashboard](http://127.0.0.1:8765/) on the computer running the service, or select **任务中心** in the Orca sidebar.
2. Select **等你确认** to find open questions. Expand a card and choose **去回答** to respond in Orca.
3. Select **办完待你看** to review new results. Opening a result marks it as read. Find it again under **办完已阅**.
4. Select the active filter again to return to the overview. Use search to locate older conversations.

The address `127.0.0.1` always refers to the device you are using. Opening that address on a phone will not reach a service running on your computer.

## Choose what to look at first

| Panel label | When to use it |
| --- | --- |
| 等你确认 · Needs your input | An agent has a specific question or decision for you. |
| 在做 · In progress | Check what an agent is working on. |
| 等你安排 · Next steps | Revisit a paused conversation and decide what to do next. |
| 办完待你看 · Ready for review | Read new results you have yet to open. |

Suppose one agent is checking a release package while another drafts release notes. The first asks whether to include legacy settings. The second finishes the draft. Answer the packaging question under **Needs your input**, then open the draft under **Ready for review**.

## Keep the list focused

- **Snooze (搁置)** a topic until the conversation becomes active again.
- **Ignore (忽略)** a topic to hide it, including its current question. A new question that needs your input brings it back.
- Use **Undo (撤销)** in the notification to reverse either action. Browse older conversations from **近期** or use search.

## Troubleshooting and privacy

If neither view loads, check that the local service is running on the configured port. If the browser works but the panel is empty, check that Orca has enabled the plugin and approved its execution, then refresh the panel.

The local panel runs a Node.js process with your user permissions. The dashboard can show full messages and project names. Redact sensitive details before sharing screenshots and keep links containing access keys private. Disabling the panel in Orca may leave a separately configured service running.
