# Mapping repo

Source of truth for teams, what they own, how they estimate and how their work maps to Finance buckets.
Each team owns one file and changes it by pull request. This folder is a local stand-in; move it into its own
Git repo (`git init`) and later point `MAPPING_REPO` at its URL.

```
costs.yaml            fixed monthly cost per team (Finance owns this; dummy until provided)
buckets.yaml          Finance buckets, Jira initiative -> bucket, pool split keys (Finance/PM own this)
settings.yaml         weights, thresholds, GitHub-Jira linking rules, pilot simulation overlay
teams/<team-id>.yaml  one file per team (copy teams/TEMPLATE.yaml.example)
```

Check after every edit (from `prototype/`): `MAPPING_REPO=./mapping-repo python -m eip validate`.

## A team file
| Field | Meaning |
|---|---|
| `id`, `name`, `fte` | the team and its capacity (cost is not here, see `costs.yaml`) |
| `tools` | one entry per tool: `tool` (github, bugzilla, ...), `handles` (the team's people in that tool, used only in memory to resolve a team, never stored) and `repos` (what the team owns) |
| `estimation.method` | how the team estimates: `points`, `tshirt` or `manual` (below) |
| `bucket_mapping` | how work maps to a Finance bucket: `static` or `jira_link` (below) |

Only the `github` tool has a connector in the pilot. Handles for other tools are kept for later connectors.
A handle may belong to one team, and a repo to one team.

## Estimation methods
| Method | The team estimates with | Used as |
|---|---|---|
| `points` | story points | the number |
| `tshirt` | XS, S, M, L, XL | points from `settings.yaml` `tshirt_points` (default 1, 2, 3, 5, 8) |
| `manual` | an effort figure per ticket (hours) | the number |

Estimates are read from the Jira issue (field in `settings.yaml`); they are optional and may be sampled rather
than required for every ticket. Without an estimate, work is weighted by merged-PR size and cycle time.

## Mapping work to a Finance bucket
**`static`: a repo is mapped to a bucket by a fixed rule.** Everything merged in the team's repos counts for
`target`; `bucket_mapping.repos` overrides single repos. No Jira linking is needed, which suits teams that work on one
product. This is the pilot's starting point.

```yaml
bucket_mapping: {mode: static, target: rancher, repos: {your-org/charts: pool-appcatalog}}
```

**`jira_link`: dynamic mapping through the linked Jira ticket.** A GitHub PR or issue carries a Jira key (in the
branch, title or body, per `linking` in `settings.yaml`). The key's epic/initiative is looked up in
`initiative_map` in `buckets.yaml`, so the bucket follows the ticket. Items without a usable link go to `fallback`,
or are reported as `unmapped` if there is none. The share of linked items shows on the data-quality panels.

```yaml
bucket_mapping: {mode: jira_link, jira_projects: [ENGX], fallback: rancher}
```

A `bucket:<id>` label on a GitHub PR (prefix in `settings.yaml`) overrides either mode; set the prefix to `""` to
disable it.
