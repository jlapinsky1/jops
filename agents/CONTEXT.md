# agents - one file per role

Each file here defines one agent role, once, for every product. The body is the
system prompt. The frontmatter holds the model settings and the skills and tools
every product's copy of this role gets.

A product turns a role on in its own `apps/<product>/app.json` under `agents`,
and adds only what is specific to it there: extra skills and tools. Startup
builds one agent record per product and role from the two, with the id
`<product>-<role>`. A role marked `shared: true` gets one record, with the role
as its id.

`{product}` in the description or the body becomes the product's name.

Change a role here, not in Mission Control. Startup rebuilds every record from
these files, so an edit made in the UI to a generated agent does not survive a
restart.
