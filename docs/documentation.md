# GitHub documentation guide for CLI and agent projects

Help a new reader answer three questions quickly. What can I do with this tool? How do I start? How will I know it worked?

Use this guide for a command-line tool that also offers an agent workflow. Start with the [adoption checklist](#adopt-this-guide-in-another-repository) when bringing it to another repository.

## Design the first result

Choose one real task small enough to complete on a first visit. Write its success condition before drafting the README.

> With my own input, I can use the CLI or an agent to produce a result, find it, and check it.

For example, a converter might turn one of the reader’s images into a PDF. Both paths should explain how to pick the image, where the PDF appears, and how to check it. A sample filename illustrates what to change. The reader should be able to substitute another file without guessing.

## Build the README from the top down

Use GitHub Markdown. Give the main conclusion first and reveal detail as the reader needs it. Start with this outline. Add useful sections below the first task.

```markdown
# Project name

[What it does, who benefits, and how to use it in one or two sentences.]

[Install](#install) · [CLI Quickstart](#cli-quickstart) · [Agent Quickstart](#agent-quickstart)

[Short workflow animation and a text summary.]

## Install

[Requirements, commands, success signal, and a link to detailed setup.]

## CLI Quickstart

[Choose input. Run one command. Find and verify the result.]
[CLI image.]

## Agent Quickstart

[Open the project. Invoke the skill. Give the task and any required approval.]
[Agent image and the expected result.]

## How it works

[Native Mermaid diagram and a short explanation.]

## Guides and help

[Task guides, troubleshooting, reference, contributions, and license.]
```

### Write two short paths to the same outcome

1. Put requirements first under Install. Explain where to run commands and how to recognize success. Link unusual setup cases to a guide.
2. Make each Quickstart usable directly from its top link. Point back to shared setup. Place any permission or privacy warning before the affected action.
3. Give the CLI reader a copyable command. Explain which values to replace, the smallest useful option set, and the expected output.
4. Give the agent reader a copyable prompt, the supported invocation, and a plain-language description of what the agent does. Explain when it will ask for input or stop.
5. End each path with a concrete check and a link to the next useful task. Keep the happy path readable without expanding a troubleshooting section.

### Give each document one job

| Reader need | Where to answer it |
| --- | --- |
| Decide whether to use the tool and complete a first task | README |
| Complete a longer task or recover from a failure | Linked how-to or troubleshooting guide |
| Look up flags, outputs, or guarantees | CLI help and reference |
| Understand design and trade-offs | Architecture explanation and decision records |
| Run an agent safely | Agent instructions pointing to the same user-visible procedures |

Reuse existing files. Link directly to the relevant heading with a relative link. Keep one authoritative procedure for each task. A wiki or site is unnecessary for this layout.

### Write for scanning

Use direct language, active verbs, and short paragraphs. Address the reader as “you”. Put one action in each numbered step. Prefer descriptive links and sentence-case headings. Format commands, paths, and literal output as code. Avoid emojis, walls of text, and heavy emphasis. Keep commands selectable even when an image shows them.

## Show the workflow

Each README needs at least two static usage images and one animation, plus a separate architecture diagram. Each visual should answer a different question.

| Reader question | Visual | Source |
| --- | --- | --- |
| What do I type and what comes back? | CLI result, PNG | Freeze with terminal output |
| What do I ask the agent and what does it confirm? | Agent exchange, PNG | Freeze with a short transcript |
| What happens from input to result? | Short CLI workflow, GIF | VHS tape |
| How do the main parts fit together? | Architecture diagram | Mermaid fence in the README |

Keep a consistent terminal theme, readable type, and tight crops. Put each image beside the text it illustrates. Give images descriptive alt text and give the animation a text equivalent. Let readers choose when to view extended motion, for example with a collapsed GitHub details section.

### Make demonstrations repeatable

1. Script one input, the consequential choice, and the visible result. Skip long waits and unrelated setup.
2. Use synthetic data in an isolated workspace. Keep private paths, credentials, sessions, and real user files out of sources, rendering logs, and outputs. Label simulated or shortened sequences beside the visual.
3. Store the source text, VHS tape, tool versions, and exact regeneration commands with the assets. Record font and theme choices. Commit the rendered PNGs and GIF so GitHub can display them directly.
4. Compare commands, prompts, and success messages with actual behavior. Regenerate affected assets when that behavior changes. Review the rendered result alongside the source.

Keep rendering tools optional for everyone reading, installing, or testing the product.

### Draw one architecture view

Write a small `mermaid` flowchart directly in the README. Start with the entry points, show where work is shared, and finish at the user-visible result. Use one direction, short labels, and meaningful arrows. Aim for five to nine nodes. Omit incidental helpers.

```mermaid
flowchart TD
    Reader[Reader] --> CLI[Command line]
    Reader --> Agent[Agent]
    Agent -->|Runs| CLI
    CLI --> Core[Conversion engine]
    Core --> PDF[PDF file]
```

This example shows two ways to reach one conversion engine. Replace the labels and edges with verified relationships from the project. Check GitHub’s light and dark themes and a narrow viewport. Use native rendering only. No exported diagram or code-scanning pipeline is needed.

## Keep checks small

Run Markdown structure and offline local-link checks on the documentation in scope. Start with heading order, code fence languages, alt text, and file and heading targets. Reuse existing tooling where possible. Show the failing file, the problem, and a short fix. Keep external sites and media generation out of required checks.

Review clarity, visual counts, diagram accuracy, and beginner usability by reading the rendered page. Allow extra sections and examples. Avoid tests that prescribe exact prose, word counts, or a fixed list of headings.

## Adopt this guide in another repository

- [ ] Name the reader, one input they control, and a result they can verify.
- [ ] Identify the existing install command, CLI command, agent entry points, permissions, and guides. Check incoming links before renaming headings.
- [ ] Copy this guide into the repository. Use the outline to draft both Quickstarts around the same input.
- [ ] Render the three usage visuals from safe sources. Draw the actual architecture in Mermaid.
- [ ] Link the longer guides and assign each shared procedure one home.
- [ ] Run the small Markdown and link checks. Read the README on GitHub with and without media.
- [ ] Ask a newcomer to try either path. Can they change the input, recognize required approval, and find the result without help? Repeat for the other path.
- [ ] Record project-specific acceptance criteria separately. Keep reusable guidance here.

For structure, consult [Standard README](https://github.com/RichardLitt/standard-readme). Use [Diátaxis](https://diataxis.fr/) to separate reader needs and the [Google developer documentation style guide](https://developers.google.com/style) for editorial questions.
