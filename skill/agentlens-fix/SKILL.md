---
name: agentlens-fix
description: Make an online store readable for AI shopping agents (ChatGPT, Claude, Perplexity, Gemini). Use when asked to improve AI visibility, "AI SEO"/GEO, robots.txt for AI bots, product JSON-LD, llms.txt, or to fix issues from an AgentLens report. Runs the AgentLens audit API, applies the fixes in this codebase and re-audits until the checks pass.
---

# AgentLens fix loop

AgentLens (https://agentlens.maxim-nikitin.com) audits a store the way an AI crawler does — no JavaScript — and returns
a score, the failing checks and a ready fix task. This skill turns that into a loop: **audit → fix → deploy → re-audit**.

## 1. Audit

```bash
curl -s -X POST https://agentlens.maxim-nikitin.com/api/audit \
  -H 'Content-Type: application/json' -d '{"url": "STORE_DOMAIN_OR_URL"}' > /tmp/agentlens.json
jq '{score, platform: .facts.platform, failing: [.checks[] | select(.status != "pass") | .id]}' /tmp/agentlens.json
jq -r '.fix_prompt' /tmp/agentlens.json
```

- Ask the user for the store's public URL if you don't know it. The audit only reads public pages.
- The response has `score` (0–100), `checks[]` (`id`, `status`: pass/warn/fail, `detail.en`, `fix.en`),
  `facts` (platform, blocked bots, missing product fields, product URL, policy links) and `fix_prompt` (Markdown task).
- Limit: 10 audits per minute per IP. Don't poll in a tight loop.

## 2. Fix

Follow `fix_prompt` item by item, highest priority first. It already contains the platform-specific place to change,
code drafts (robots.txt rules, Organization/WebSite JSON-LD, llms.txt) and a "Done when" check for each item.

Rules:
- Change only what the failing checks need. No design, copy or unrelated refactors.
- Use real data: replace every placeholder (`YOUR_BRAND`, social links, contacts) with values from this codebase or ask.
- **Training crawlers (GPTBot, ClaudeBot, Google-Extended, CCBot, Applebot-Extended)**: unblocking them is the owner's
  business decision. Ask before changing their rules. Search/agent bots (OAI-SearchBot, ChatGPT-User, Claude-SearchBot,
  Claude-User, PerplexityBot, YandexBot, YandexAdditional) should be allowed on the home AND product pages — that is how a store shows up in AI answers.
- Product JSON-LD: price and priceCurrency go inside `offers`; availability is `https://schema.org/InStock` or `OutOfStock`;
  skip `aggregateRating` if the store has no real reviews — never invent ratings.
- If an item is not fixable in this codebase (e.g. robots.txt is controlled by the platform, or the WAF is in Cloudflare),
  say so and write what the owner must do in the platform admin.

Check each item locally before deploying when you can, e.g. `curl -s <url> | grep -c 'application/ld+json'`,
`curl -s <url>/robots.txt`, `curl -sI <url>/llms.txt`.

## 3. Re-audit

After the changes are deployed (the audit hits the live site, not localhost), run step 1 again and compare:

```bash
jq '{score, failing: [.checks[] | select(.status != "pass") | .id]}' /tmp/agentlens.json
```

Repeat fix → deploy → re-audit at most 3 times. Stop early if the score stops improving.

## 4. Report

Finish with: score before → after, which checks now pass, what is left and why (platform limits, owner decisions,
needs real data), and the link to the last report: `https://agentlens.maxim-nikitin.com/r/<id>` (`.id` in the JSON).
