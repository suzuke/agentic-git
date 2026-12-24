//! Explicit terminal-only workflow. The scriptable snapshots CLI never prompts.
use super::compact::{self, filename, label, short_id, PREVIEW_LIMIT};
use crate::output::{chinese, inline, text};
use crate::snapshot::{review, RestoreError, SnapshotRow};
use std::io::{self, IsTerminal, Write};
use std::path::Path;

const USAGE: &str = "agentic-git recover [--repo <path>]";

pub(super) fn run(args: &[String]) -> i32 {
    let dir = match args {
        [] => Path::new("."),
        [flag, path] if flag == "--repo" && !path.is_empty() && !path.starts_with('-') => {
            Path::new(path)
        }
        [flag] if flag == "-h" || flag == "--help" => {
            println!("{USAGE}");
            println!("{}", text(
                "Preview a snapshot from this worktree. Only y restores files. The index stays unchanged.",
                "預覽這個工作區的快照。只有 y 會寫回工作檔，暫存區不變。"
            ));
            return 0;
        }
        _ => {
            eprintln!("{USAGE}");
            return 2;
        }
    };
    if !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        eprintln!("{}", text(
            "Recovery needs an interactive terminal. For scripts use snapshots restore --dry-run --json.",
            "請在互動終端機執行。腳本預覽請用 snapshots restore --dry-run --json。"
        ));
        return 2;
    }
    match session(&crate::resolve_real_git(), dir) {
        Ok(true) => 0,
        Ok(false) => {
            println!(
                "{}",
                text("Cancelled. Nothing restored.", "已取消，未寫回。")
            );
            1
        }
        Err(e) => {
            if let Some(code) = compact::restore_error(&e) {
                return code;
            }
            match &e {
                RestoreError::NoSuchSnapshot(_) => eprintln!(
                    "{}",
                    text(
                        "Snapshot no longer available. Nothing restored.",
                        "快照已不存在，未寫回。"
                    )
                ),
                RestoreError::Git(msg) => eprintln!(
                    "{}  {}",
                    text("Recovery stopped.", "已停止復原。"),
                    inline(msg.trim())
                ),
                RestoreError::PreRestoreFailed(msg) => eprintln!(
                    "{}  {}",
                    text("Backup failed. Nothing restored.", "備份失敗，未寫回。"),
                    inline(msg.trim())
                ),
                _ => return super::print_restore_error(&e),
            }
            1
        }
    }
}

// A partial line ending in EOF is never a confirmation.
fn ask(prompt: &str) -> Result<String, RestoreError> {
    print!("{prompt} › ");
    let mut line = String::new();
    io::stdout()
        .flush()
        .and_then(|_| io::stdin().read_line(&mut line))
        .map_err(|e| RestoreError::Git(e.to_string()))?;
    Ok(line.strip_suffix('\n').unwrap_or("").trim().to_owned())
}

fn choose(
    git: &str,
    dir: &Path,
    rows: &[SnapshotRow],
    start: &mut usize,
) -> Result<Option<usize>, RestoreError> {
    if rows.len() == 1 {
        return Ok(Some(0));
    }
    loop {
        let end = (*start + PREVIEW_LIMIT).min(rows.len());
        let range = format!("{}–{} / {}", *start + 1, end, rows.len());
        println!(
            "{}  {range}",
            text("Choose a snapshot · newest first", "選快照 · 最新在前")
        );
        for (i, row) in rows.iter().enumerate().take(end).skip(*start) {
            let mut hint = String::new();
            if let Some((name, more)) = review::saved_files(git, dir, row) {
                hint.push_str("  ");
                let name = filename(&name);
                if name.chars().count() > 28 {
                    hint.push('…');
                    hint.extend(name.chars().skip(name.chars().count() - 27));
                } else {
                    hint.push_str(&name);
                }
                if more > 0 {
                    hint.push_str(&format!(" +{more}"));
                }
            }
            println!("  {}  {}  {}{hint}", i + 1, label(row), short_id(row));
        }
        let mut prompt = text("Number to preview", "輸入編號預覽").to_owned();
        if end < rows.len() {
            prompt.push_str(text("   n next", "   n 下一頁"));
        }
        if *start > 0 {
            prompt.push_str(text("   p previous", "   p 上一頁"));
        }
        prompt.push_str(text("   q cancel", "   q 取消"));
        match ask(&prompt)?.as_str() {
            "" | "q" => return Ok(None),
            "n" if end < rows.len() => *start = end,
            "p" if *start > 0 => *start -= PREVIEW_LIMIT,
            input => {
                if let Ok(n) = input.parse::<usize>() {
                    if (*start + 1..=end).contains(&n) {
                        return Ok(Some(n - 1));
                    }
                }
                println!(
                    "{}",
                    text("Choose a number on this page.", "請選這一頁的編號。")
                );
            }
        }
    }
}

fn session(git: &str, dir: &Path) -> Result<bool, RestoreError> {
    let rows = review::candidates(git, dir)?;
    let mut start = 0;
    while let Some(index) = choose(git, dir, &rows, &mut start)? {
        let row = &rows[index];
        let review = review::Review::preview(git, dir, row)?;
        println!("{}  {}", label(row), short_id(row));
        compact::review(&review.plan);
        let paths = &review.plan.paths;
        if paths.is_empty() {
            if rows.len() == 1 {
                return Ok(true);
            }
            continue;
        }
        let mut prompt = text("y restore", "y 寫回").to_owned();
        if paths.len() > 1 {
            if chinese() {
                prompt.push_str(&format!("全部 {} 項", paths.len()));
            } else {
                prompt.push_str(&format!(" all {} paths", paths.len()));
            }
        }
        prompt.push_str(text("   v view saved text", "   v 看快照內容"));
        if rows.len() > 1 {
            prompt.push_str(text("   b back", "   b 重選"));
        }
        prompt.push_str(text("   q cancel", "   q 取消"));
        loop {
            match ask(&prompt)?.as_str() {
                "" | "q" | "n" => return Ok(false),
                "b" if rows.len() > 1 => break,
                "a" if paths.len() > PREVIEW_LIMIT => {
                    for name in paths {
                        println!("  {}", filename(name));
                    }
                }
                "v" => {
                    for name in paths.iter().take(PREVIEW_LIMIT) {
                        println!("  {} · {}", filename(name), text("saved text", "快照內容"));
                        match review.excerpt(git, name) {
                            Some(body) => print_excerpt(&body),
                            None => println!(
                                "    {}",
                                text("No short text preview available.", "無法顯示短文字預覽。")
                            ),
                        }
                    }
                    if paths.len() > PREVIEW_LIMIT {
                        let more = paths.len() - PREVIEW_LIMIT;
                        if chinese() {
                            println!("  另有 {more} 個路徑未顯示內容。");
                        } else {
                            println!("  {more} more files without excerpts.");
                        }
                    }
                }
                "y" => {
                    let outcome = review.apply(git, dir)?;
                    compact::restore(&outcome, false);
                    return Ok(true);
                }
                _ => println!(
                    "{}",
                    text(
                        "Nothing written. Choose an option below.",
                        "尚未寫回。請選下方的動作。"
                    )
                ),
            }
        }
    }
    Ok(false)
}

fn print_excerpt(body: &str) {
    const LIMIT: usize = 6;
    let lines: Vec<_> = body.lines().collect();
    if lines.is_empty() {
        println!("    {}", text("(empty)", "（空白檔案）"));
    }
    for (i, line) in lines.iter().enumerate() {
        if lines.len() > LIMIT && (LIMIT / 2..lines.len() - LIMIT / 2).contains(&i) {
            if i == LIMIT / 2 {
                let n = lines.len() - LIMIT;
                if chinese() {
                    println!("    … 省略 {n} 行");
                } else {
                    println!("    … {n} lines omitted");
                }
            }
            continue;
        }
        let safe = inline(line);
        let mut chars = safe.chars();
        let shown: String = chars.by_ref().take(100).collect();
        let suffix = if chars.next().is_some() { "…" } else { "" };
        println!("    │ {shown}{suffix}");
    }
}
