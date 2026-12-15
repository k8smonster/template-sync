# template-sync

template-sync action for Gitea Actions (gitea 1.26.0).

| `mode` | where to launch | what it does |
|---|---|---|
| `assemble` | `template/<name>` | build repo from layers `devops/template` and open PR |
| `update` | service repo | 3-way merge of `template/<name>` into the service and PR |
| `check` | `devops/template` | build templates, check YAML and JSON |

## template.yml

`template/templates/<name>.yml`:

```yaml
layers: [common, gitflow, go, backend-go]
overwrite:              # last layer replace file
  - "Dockerfile"
  - "**/*.json"
```

Everything else is **added** in the order of the layers
The merging process does not understand the file structure:
YAML can only be continued if the lower layer ends with an open list
Paths are written as in `.gitignore`

The layers hold plain files. `template/<name>` is the assembled result:
exactly the files a service gets, plus `.template-sync.yml` (written by `assemble`, do not put it in a layer):

```yaml
source: devops/template      # where the layers are
name: backend-go
sha: <commit of source>      # the version template/<name> was built from
template: template/backend-go
```

## how a service gets updates

    devops/template --assemble--> template/<name> --"from template" button--> service
                                        ^                                        |
                                        +--------------- update (PR) ------------+

The button copies `.template-sync.yml` into the service. `update` rebuilds the layers at that `sha`
(the base), takes `template/<name>@template-ref` (the new version), and merges both into the service
with `git merge-tree`. Local changes stay, conflicts are committed as markers and listed in the PR.
A pull request with conflicts gets the title prefix `WIP:`, so Gitea does not let it be merged with markers in the files.
Remove the prefix after the conflicts are resolved.
After the merge the service holds the new marker, so the next run starts from there.
`assemble` keeps the old `sha` while the assembled files do not change, so a commit in `devops/template`
that touches another template does not open a PR here. Do not edit `template/<name>` by hand.

## template variables

The "from template" button replaces `$REPO_NAME`, `${REPO_OWNER_LOWER}` and the like in the files that match
a glob of `.gitea/template` (a file of the template). The service then differs from the template in these lines.
`update` replaces the variables the same way in the base and in the new template before the merge, with
the service as `REPO_*` and `template/<name>` as `TEMPLATE_*`: they are not conflicts.
The description and the links come from the API of the server. File names are not touched.

A name that is not a variable is not kept by Gitea, the dollar is dropped: `${{ env.X }}` becomes `{ env.X }`.
To get an expression in the service, write `$${{ env.X }}` in the template (two dollars, two braces).

## first run

1. repo_bot: user with access to read source and write to receivers repos.
   they token (perms to repos and issues) put to org secrets `TEMPLATE_BOT_TOKEN`.
2. to empty `template/<name>` add `.gitea/workflows/template-sync.yml`; the same file lives in layer `common`
   (see `examples/`): it runs `assemble` in the `template` org and `update` everywhere else.
   Mark `template/<name>` as a template repository in its settings.
3. Create services with the **«from template»** button of `template/<name>`. Nothing else to run.
   The bot token needs to be in the service secrets (org secret `TEMPLATE_BOT_TOKEN` does it).

## params

| param | default |
|---|---|
| `mode`, `token` | required |
| `source`, `source-ref` | `devops/template`, `main` |
| `name` | in `assemble` repo name; in `check` required |
| `template-ref` | `main` |
| `base-branch` | base repo branch |
| `pr-branch` | `template-sync` (allow `{sha}`) |
| `pr-title`, `pr-body`, `commit-message` | text |
| `labels`, `reviewers`, `assignees` | empty, throught `,` |
| `on-conflict` | `pr` (or `fail`) |
| `automerge`, `dry-run` | `false` |

outputs: `changed`, `pr-number`.

## behavior

- `assemble`: if some people commit to PR branch - action don't touch this, until this PR is sorted out
- `update`: if some people commit to PR branch (resolve conflicts, fix files), a newer template is merged on top of
  their work with a new commit and a plain push, nothing is rewritten. The branch's own `.template-sync.yml` says
  what it already holds. New conflicts put `WIP:` into the title; without conflicts the text of the PR stays as it is.
  A branch with work of people but without an open PR is left alone
- `automerge` on the repo will merge the PR immediately without any mandatory checks
- if template version don't change - PR will not be created
- PR, closed without merge, on next run will be open again 

## tests

`pip install -r requirements.txt pytest && python3 -m pytest`. Gitea api is replaced with a mock; git runs for real on local repos
