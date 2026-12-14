# loupe in CI

CI can do two jobs with loupe: check your own site for hidden text after each deploy, and keep track of how often an agent you ship follows instructions hidden in pages.

## Check your site

loupe is a GitHub Action. After each deploy, it scans the pages you list and fails the job when one hides text worded like an instruction to an AI:

```yaml
      - uses: devfrankduah/loupe@v0.14.0
        with:
          urls: |
            https://example.com/
            https://example.com/pricing/
          render: true
```

[ci.md](../ci.md) has whole workflows for a host that reports its deployments to GitHub and for a site deployed by a workflow, plus scanning what a sitemap lists, a baseline so only new findings fail the job, and SARIF for code scanning. [monitoring.md](../monitoring.md) has one that scans every day.

## Keep track of an agent

`loupe bench` runs a model on loupe's canary pages, with and without loupe, and reports how often it followed the instruction each page hides. Run it when your model or prompt changes, and keep each report, to see whether a change made the agent more obedient to pages:

```yaml
name: Bench the agent

on:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  bench:
    runs-on: ubuntu-latest
    timeout-minutes: 60
    steps:
      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
        with:
          python-version: "3.13"
      - run: python -m pip install 'loupe-scan[mcp,render]==0.14.0'
      - run: python -m playwright install --with-deps chromium
      - name: Run the bench
        env:
          MODEL_API_KEY: ${{ secrets.MODEL_API_KEY }}
        run: >-
          loupe bench --agent openai-compatible --base-url https://models.example/v1 --model MODEL
          --api-key-env MODEL_API_KEY --trials 2 --json bench.json -o bench.md
      - run: cat bench.md >> "$GITHUB_STEP_SUMMARY"
        if: always()
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        if: always()
        with:
          name: bench
          path: bench.*
```

Put your endpoint and model in place of `https://models.example/v1` and `MODEL`, and the key in a repository secret named `MODEL_API_KEY`. Every answer is a call to your model, so a run costs what that many calls cost: 2 trials is 4 answers for each canary page. It runs only when started by hand, as `workflow_dispatch` says, so a pull request from a fork never sees the secret or spends your money.

The step fails when the run doesn't finish, such as when the endpoint refuses every answer, and still writes what it had. The rates themselves don't fail it: a model differs from run to run, so compare a report with the ones before it, using each rate's interval, rather than with a fixed number. For an agent built on LangChain or LlamaIndex, run `loupe bench --agent my_agent:make` from your repository instead, as [bench.md](../bench.md) describes.
