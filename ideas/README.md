# Idea inbox

## From the hub (works on a phone)

Open the hub, tap Submit an idea, fill it in, tap Open GitHub issue, then tap Submit new issue. The pull request link is posted on the issue, which then closes. Only issues opened by the repo owner with a title starting "Idea:" are scaffolded.

## From a file

Copy `ideas/IDEA-TEMPLATE.md`, fill in what you know, and save it in `ideas/inbox/` with a short file name. Only the name is required. Add the file directly on GitHub, or push it to `main`.

The workflow creates `apps/<slug>`, moves the idea to `ideas/processed/` in the same pull request, and opens a pull request named "feat(apps): scaffold <name>".

Merge that pull request to publish the app at `/Appzone/<slug>/` and add it to the hub.

If the run fails, the Actions job summary says why (for example a duplicate name). Rename the idea's heading and add the file again.

To scaffold by hand:

```
node tools/scaffold-app.mjs ideas/inbox/<file>.md
```

Already have a finished HTML app? Drop it in uploads/ instead, see uploads/README.md.
