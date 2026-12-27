<!-- Create the file with `sbmap new <map> --title "<the structural question>" --type architecture`
     (it writes the properties), then replace its body sections with these. -->

## Background

<how this part works today and why, two to four plain sentences; name the one or two wiki articles you read with
`sbmap set <map> <n> wiki=<article>`, or `wiki=none`>

## Question

<the structure to decide, and the tickets waiting on it, each as a wikilink>

## Today

```mermaid
flowchart LR
    %% the structure as the code has it now, real names only
```

## Contract

<!-- Required to resolve (`sbmap set <map> <n> contract=...`). Every ticket this one blocks reads it in its
     brief, so write only what they must not rediscover: -->

- Names: <the types, functions, files and properties, spelled as the code will have them>
- Shapes: <the fields and formats that pass between parts>
- Files: <which file owns what>
- Seams: <where two of the blocked tickets meet (a function and its callers, a schema and its reader), and which ticket edits those lines>

## Answer

<!-- appended on resolution, dated -->

```mermaid
flowchart LR
    %% the decided structure
```

- <each rule the diagram cannot show>
- R: <ruling made with nobody to ask>, cost if wrong: <…>

## Comments
