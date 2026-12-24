//! Zero-context edits, all expressed in line coordinates of the *same* base.
//! We never apply a patch with fuzzy matching to a user's files. A binary or
//! unrecognised change is opaque and can only be compared by its object ID.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(super) struct Edit {
    start: usize,
    end: usize,
    added: Vec<u8>,
}

fn range(token: &str, sign: char) -> Option<(usize, usize)> {
    let value = token.strip_prefix(sign)?;
    let (line, count) = value.split_once(',').unwrap_or((value, "1"));
    let n: usize = count.parse().ok()?;
    let pos: usize = line.parse().ok()?;
    Some((pos.checked_sub(usize::from(n != 0))?, n))
}

pub(super) fn parse(bytes: &[u8]) -> Option<Vec<Edit>> {
    let mut edits = Vec::new();
    let mut lines = bytes.split_inclusive(|b| *b == b'\n').peekable();
    while let Some(line) = lines.next() {
        if !line.starts_with(b"@@ ") {
            if !edits.is_empty() {
                return None;
            }
            continue;
        }
        // The optional function name after @@ can contain arbitrary bytes.
        let mut fields = line.split(|&b| b == b' ').skip(1);
        let (start, removed) = range(std::str::from_utf8(fields.next()?).ok()?, '-')?;
        let (_, added) = range(std::str::from_utf8(fields.next()?).ok()?, '+')?;
        if removed == 0 && added == 0 {
            return None;
        }
        let mut edit = Edit {
            start,
            end: start.checked_add(removed)?,
            added: vec![],
        };
        for prefix in *b"-+" {
            for _ in 0..if prefix == b'-' { removed } else { added } {
                let line = lines.next()?.strip_prefix(&[prefix])?;
                // Git appends an extra newline before the no-newline marker.
                let data = if lines.peek().is_some_and(|next| next.starts_with(b"\\ ")) {
                    lines.next();
                    line.strip_suffix(b"\n")?
                } else {
                    line
                };
                if prefix == b'+' {
                    edit.added.extend_from_slice(data);
                }
            }
        }
        edits.push(edit);
    }
    (!edits.is_empty()).then_some(edits)
}

fn intersects(a: &Edit, b: &Edit) -> bool {
    // Two insertions compete for the same gap. An insertion at the very
    // edge of a replacement can be placed before or after it unambiguously.
    (a.start == a.end && b.start == b.end && a.start == b.start)
        || (a.start < b.end && b.start < a.end)
}

// A zero-width insertion and an adjacent line replacement can be one
// Git hunk in a contaminated candidate. Compare the inserted lines at
// this boundary, without rejecting an unrelated edit next to the gap.
fn carries_insertion(owner: &Edit, candidate: &Edit) -> bool {
    if owner.start != owner.end
        || candidate.added.is_empty()
        || (owner.start != candidate.start && owner.start != candidate.end)
    {
        return false;
    }
    let lines: std::collections::HashSet<_> =
        owner.added.split_inclusive(|b| *b == b'\n').collect();
    candidate
        .added
        .split_inclusive(|b| *b == b'\n')
        .any(|line| lines.contains(line))
}

pub(super) fn overlaps(owner: &[Edit], edit: &Edit) -> bool {
    let first = owner.partition_point(|p| p.end < edit.start);
    owner[first..]
        .iter()
        .take_while(|p| p.start <= edit.end)
        .any(|p| intersects(p, edit) || carries_insertion(p, edit))
}

// A clean task next to a pre-existing edit becomes one hunk in the final
// diff. Coalesce adjacent hunks before comparing their replacement bytes.
fn combine(original: &[Edit], task: &[Edit]) -> Vec<Edit> {
    let mut edits = [original, task].concat();
    edits.sort_by_key(|e| (e.start, e.end));
    let mut merged: Vec<Edit> = vec![];
    for mut e in edits {
        if let Some(last) = merged.last_mut() {
            if last.end == e.start {
                last.end = e.end;
                last.added.append(&mut e.added);
                continue;
            }
        }
        merged.push(e);
    }
    merged
}

// Apply exact zero-context edits to their original base, in memory only.
// Both sides must be in the same line coordinates. Never use patch fuzz,
// conflict markers, or a guessed repair for overlapping changes.
pub(super) fn project(base: &[u8], layer: &[Edit], task: &[Edit]) -> Option<Vec<u8>> {
    if task.iter().any(|e| overlaps(layer, e)) {
        return None;
    }
    let mut result = Vec::new();
    let mut lines = base.split_inclusive(|b| *b == b'\n');
    let mut pos = 0;
    for change in combine(layer, task) {
        if change.start < pos || change.end < change.start {
            return None;
        }
        for _ in pos..change.start {
            result.extend_from_slice(lines.next()?);
        }
        for _ in change.start..change.end {
            lines.next()?;
        }
        result.extend_from_slice(&change.added);
        pos = change.end;
    }
    for line in lines {
        result.extend_from_slice(line);
    }
    Some(result)
}

// A tool may leave a new, uncommitted edit next to a draft. Git reports
// both as a single hunk. Split only unambiguous one-for-one replacements
// in the comparison, not insertions or hunks that change the line count.
fn separate(edits: &[Edit]) -> Vec<Edit> {
    let mut out = Vec::new();
    for e in edits {
        let count = e.end - e.start;
        let lines = e.added.split_inclusive(|b| *b == b'\n');
        if count > 1 && lines.clone().count() == count {
            out.extend(lines.enumerate().map(|(n, bytes)| Edit {
                start: e.start + n,
                end: e.start + n + 1,
                added: bytes.to_vec(),
            }));
        } else {
            out.push(e.clone());
        }
    }
    out
}

// Check both layers independently. Moving a working edit to the index or
// silently unstaging a line must fail even when the file on disk is intact.
pub(super) fn preserved(layer: &[Edit], other: &[Edit], task: &[Edit], actual: &[Edit]) -> bool {
    let expected = combine(layer, task);
    if actual == expected {
        return true;
    }
    let required = separate(&expected);
    let mut wanted = required.iter().peekable();
    for edit in &separate(actual) {
        if wanted.next_if_eq(&edit).is_none() && overlaps(other, edit) {
            return false;
        }
    }
    wanted.next().is_none()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn edit(start: usize, end: usize, data: &[u8]) -> Edit {
        Edit {
            start,
            end,
            added: data.to_vec(),
        }
    }

    #[test]
    fn zero_context_offsets_and_missing_newlines() {
        let data=b"diff --git a/test b/test\n--- a/test\n+++ b/test\n@@ -0,0 +1 @@\n+before\n@@ -3 +4,2 @@ \xff\n-old\n\\ No newline at end of file\n+++ header\n+\xff\n\\ No newline at end of file\n";
        assert_eq!(
            parse(data),
            Some(vec![
                edit(0, 0, b"before\n"),
                edit(2, 3, b"++ header\n\xff")
            ])
        );
        assert_eq!(
            parse(b"@@ -1,2 +0,0 @@\n-a\n-b\n"),
            Some(vec![edit(0, 2, b"")])
        );
    }

    #[test]
    fn opaque_changes_are_not_empty_patches() {
        for data in [
            b"Binary files a and b differ\n".as_slice(),
            b"",
            b"@@ -0 +1 @@\n-a\n+b\n",
            b"@@ -1,2 +0,0 @@\n-a\n",
            b"@@ -2 +3 @@\n-a\n+b\n+more\n",
        ] {
            assert_eq!(parse(data), None);
        }
    }

    #[test]
    fn adjacent_replacements_and_gaps() {
        let line = edit(1, 3, b"new\n");
        let same = edit(1, 2, b"user\n");
        assert!(intersects(&line, &same));
        for (n, conflict) in [(0, false), (1, false), (2, true), (3, false), (4, false)] {
            let insert = edit(n, n, b"i\n");
            assert_eq!(intersects(&insert, &line), conflict);
            assert_eq!(intersects(&line, &insert), conflict);
            assert!(intersects(&insert, &insert));
        }
        assert!(!intersects(&line, &edit(3, 4, b"adjacent\n")));
    }

    #[test]
    fn insertion_in_a_larger_replacement_is_not_a_new_task() {
        let draft = [edit(2, 2, b"owner\nsecond\n")];
        assert!(overlaps(&draft, &edit(1, 2, b"task\nowner\nsecond\n")));
        assert!(overlaps(&draft, &edit(2, 3, b"owner\ntask\n")));
        assert!(!overlaps(&draft, &edit(2, 3, b"task\n")));
        assert!(!overlaps(&draft, &edit(2, 3, b"task owner\n")));
        assert!(!overlaps(&draft, &edit(4, 5, b"owner\n")));
    }

    #[test]
    fn projection_is_exact_and_never_guesses_overlaps() {
        let base = b"one\ntwo\nthree";
        let owner = [edit(0, 1, b"A\n")];
        let task = [edit(2, 3, b"C")];
        assert_eq!(project(base, &owner, &task).unwrap(), b"A\ntwo\nC");
        assert_eq!(
            project(base, &owner, &[edit(1, 2, b"")]).unwrap(),
            b"A\nthree"
        );
        assert!(project(base, &owner, &[edit(0, 1, b"D\n")]).is_none());
        assert!(project(base, &[], &[edit(4, 5, b"x")]).is_none());
    }

    #[test]
    fn task_and_draft_can_become_one_hunk() {
        let draft = [edit(0, 1, b"A\n")];
        let task = [edit(1, 2, b"B\n")];
        assert!(preserved(&draft, &[], &task, &[edit(0, 2, b"A\nB\n")]));
        assert!(!preserved(&draft, &[], &task, &draft)); // staged reversal
        assert!(!preserved(&draft, &[], &task, &task)); // lost draft
        assert!(!preserved(&draft, &[], &task, &[edit(0, 2, b"A\nB")]));
    }

    #[test]
    fn extra_uncommitted_neighbor_can_stay_in_its_own_layer() {
        let draft = [edit(1, 2, b"owner\n")];
        let both = [edit(1, 3, b"owner\ntask\n")];
        assert!(preserved(&draft, &[], &[], &both));
        assert!(!preserved(&[], &draft, &[], &both)); // just staged the user's work
        assert!(!preserved(&draft, &both, &[], &both)); // brought in the user's second line
        assert!(!preserved(
            &draft,
            &[],
            &[],
            &[edit(1, 3, b"changed\ntask\n")]
        ));
    }

    #[test]
    fn no_cross_layer_moves_but_separate_new_edits_are_ok() {
        let staged = [edit(1, 2, b"staged\n")];
        let file = [edit(1, 2, b"working\n")];
        assert!(preserved(
            &staged,
            &file,
            &[],
            &[staged[0].clone(), edit(4, 5, b"more\n")]
        ));
        assert!(!preserved(&staged, &file, &[], &file));
        assert!(!preserved(&[], &file, &[], &file));
        assert!(!preserved(&file, &staged, &[], &staged));
    }
}
