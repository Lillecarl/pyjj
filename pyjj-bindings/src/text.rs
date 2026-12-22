//! Word wrap, as jj's `cli/src/text_util.rs` does it.

use pyo3::prelude::*;
use unicode_width::UnicodeWidthChar as _;

struct Word {
    start: usize,
    end: usize,
    /// Terminal columns.
    width: usize,
    /// Spaces between this word and the next one.
    gap: usize,
}

/// Where `text` breaks at `width` terminal columns: the `(start, end)`
/// character range of each output line, in order. A line breaks at spaces
/// only, and the spaces a break replaces are in no range; a word wider
/// than `width` stays whole on a line of its own.
#[pyfunction]
pub fn wrapped_lines(text: &str, width: usize) -> Vec<(usize, usize)> {
    let mut lines = Vec::new();
    let mut offset = 0;
    for line in text.split('\n') {
        wrap_line(line, offset, width, &mut lines);
        offset += line.chars().count() + 1;
    }
    lines
}

/// `textwrap::wrap_algorithms::wrap_first_fit` over one line's words.
fn wrap_line(line: &str, offset: usize, width: usize, lines: &mut Vec<(usize, usize)>) {
    let words = split_words(line, offset);
    let (mut first, mut used) = (0, 0);
    for (index, word) in words.iter().enumerate() {
        if index > first && used + word.width > width {
            lines.push((words[first].start, words[index - 1].end));
            (first, used) = (index, 0);
        }
        used += word.width + word.gap;
    }
    lines.push(match (words.get(first), words.last()) {
        (Some(first), Some(last)) => (first.start, last.end),
        _ => (offset, offset),
    });
}

/// The words of `line`. Leading spaces make an empty first word, so an
/// indent stays.
fn split_words(line: &str, offset: usize) -> Vec<Word> {
    let mut words: Vec<Word> = Vec::new();
    let mut in_gap = true;
    for (index, c) in line.chars().enumerate() {
        let at = offset + index;
        if c == ' ' {
            if words.is_empty() {
                words.push(Word { start: at, end: at, width: 0, gap: 0 });
            }
            words.last_mut().expect("a word precedes the gap").gap += 1;
            in_gap = true;
        } else {
            if in_gap {
                words.push(Word { start: at, end: at, width: 0, gap: 0 });
                in_gap = false;
            }
            let word = words.last_mut().expect("the word just started");
            word.end = at + 1;
            word.width += c.width().unwrap_or(0);
        }
    }
    words
}
