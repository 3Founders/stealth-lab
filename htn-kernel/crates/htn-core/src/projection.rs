//! The bounded expression evaluator behind `inputs:`, `outputs:`, `when:` and `assert:`.
//!
//! ## Why not a scripting language
//!
//! A workflow file is data that a person reads and edits. It cannot carry a Turing-complete
//! program, or every review becomes a code review and every host needs a sandbox for the
//! expression itself. The grammar here is deliberately small — paths, literals, four casts,
//! arithmetic, comparison, `and`/`or`/`not` — and it is bounded twice over: an expression larger
//! than [`MAX_NODES`] is refused at parse time, and evaluation is a fold over a tree, so there
//! is no loop to bound.
//!
//! ## Why it reports reads
//!
//! [`eval`] returns the value *and* the set of blackboard keys the expression touched. That set
//! is the whole basis of information-flow control: a step's output sensitivity is the maximum
//! sensitivity of what it read, and it is computed from what actually ran, not from what the
//! author promised in `inputs:`. An expression cannot launder a `Private` value into a `Public`
//! one by concatenating it into a summary, because the summary inherits the read.

use std::collections::HashSet;

use indexmap::IndexMap;
use serde_json::Value;

use crate::blackboard::{BlackboardDoc, FieldEntry, StepRecord, StepStatus};
use crate::parser::StepCoord;
use crate::KernelError;

/// The most nodes one expression may have. A workflow expression is a projection, not a program.
pub const MAX_NODES: usize = 256;

/// What an expression can see.
pub struct EvalCtx<'a> {
    pub fields: &'a IndexMap<String, FieldEntry>,
    pub steps: &'a IndexMap<StepCoord, StepRecord>,
    /// When set, `$` resolves against this value instead of the blackboard fields. A step's
    /// `outputs:` are projected against its raw output, which is not on the blackboard yet.
    pub root: Option<&'a Value>,
}

impl<'a> EvalCtx<'a> {
    pub fn from_doc(doc: &'a BlackboardDoc, root: Option<&'a Value>) -> Self {
        Self {
            fields: &doc.fields,
            steps: &doc.steps,
            root,
        }
    }
}

#[derive(Clone, Debug)]
pub struct EvalOut {
    pub value: Value,
    /// Blackboard field keys read. `steps.*` reads are structural, not data, and are omitted.
    pub reads: HashSet<String>,
}

/// Evaluate `expr`, returning the value and every field key it read.
pub fn eval(expr: &str, ctx: &EvalCtx<'_>) -> Result<EvalOut, KernelError> {
    let node = parse(expr)?;
    let mut reads = HashSet::new();
    let value = eval_node(&node, ctx, &mut reads)?;
    Ok(EvalOut { value, reads })
}

/// The keys `expr` would read, without evaluating it. Used by the parser and the IFC pass.
pub fn reads_of(expr: &str) -> Result<Vec<String>, KernelError> {
    let node = parse(expr)?;
    let mut reads = HashSet::new();
    collect_reads(&node, &mut reads);
    let mut out: Vec<String> = reads.into_iter().collect();
    out.sort();
    Ok(out)
}

/// True when `expr` is a single optional path (`$.key?`), i.e. one whose absence is not an error.
///
/// Callers use it to tell "the value is null because it was absent" from "the value is null because
/// that is what the document produced": only the first should be left off the blackboard and out of
/// a request payload. An expression that is not a bare path (`$.a? + 1`, `[$.a?]`) is not optional
/// as a whole, and reports `false`.
pub fn is_optional(expr: &str) -> bool {
    matches!(parse(expr), Ok(Node::Path { optional: true, .. }))
}

/// JSON truthiness for `when:` and `assert:`: false, null, 0, "" and empty containers are false.
pub fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

// ----------------------------------------------------------------------- AST

#[derive(Clone, Debug)]
enum Node {
    Lit(Value),
    /// A path, and whether it was written with a trailing `?` (`$.seed_doc_text?`).
    ///
    /// `optional` is the difference between "the buyer skipped this" and "the document names a
    /// field nobody wrote". A missing *required* key must still be a loud `UnknownPath`: a typo in
    /// an input name otherwise becomes a silently empty model prompt.
    Path { path: String, optional: bool },
    List(Vec<Node>),
    Call(String, Vec<Node>),
    Binary(&'static str, Box<Node>, Box<Node>),
    Unary(&'static str, Box<Node>),
}

fn collect_reads(node: &Node, out: &mut HashSet<String>) {
    match node {
        Node::Path { path, .. } => {
            if let Some(key) = field_head(path) {
                out.insert(key);
            }
        }
        Node::List(items) | Node::Call(_, items) => {
            for item in items {
                collect_reads(item, out);
            }
        }
        Node::Binary(_, left, right) => {
            collect_reads(left, out);
            collect_reads(right, out);
        }
        Node::Unary(_, inner) => collect_reads(inner, out),
        Node::Lit(_) => {}
    }
}

/// The blackboard key a path reads, if it reads one.
fn field_head(path: &str) -> Option<String> {
    if path.starts_with("steps.") {
        return None;
    }
    let rest = path.strip_prefix('$').unwrap_or(path);
    let rest = rest.strip_prefix('.').unwrap_or(rest);
    if rest.is_empty() {
        return None;
    }
    let end = rest.find(['.', '[']).unwrap_or(rest.len());
    let head = &rest[..end];
    if head.is_empty() {
        None
    } else {
        Some(head.to_string())
    }
}

// --------------------------------------------------------------------- lexer

#[derive(Clone, Debug, PartialEq)]
enum Tok {
    Word(String),
    Str(String),
    Num(f64),
    Lit(Value),
    Op(&'static str),
    LParen,
    RParen,
    LBracket,
    RBracket,
    Comma,
}

fn is_word_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, '_' | '$' | '.' | '?')
}

fn lex(src: &str) -> Result<Vec<Tok>, KernelError> {
    let chars: Vec<char> = src.chars().collect();
    let mut out: Vec<Tok> = Vec::new();
    let mut i = 0;

    while i < chars.len() {
        let c = chars[i];
        if c.is_whitespace() {
            i += 1;
            continue;
        }
        let next = chars.get(i + 1).copied();

        match c {
            '(' => {
                out.push(Tok::LParen);
                i += 1;
            }
            ')' => {
                out.push(Tok::RParen);
                i += 1;
            }
            '[' => {
                out.push(Tok::LBracket);
                i += 1;
            }
            ']' => {
                out.push(Tok::RBracket);
                i += 1;
            }
            ',' => {
                out.push(Tok::Comma);
                i += 1;
            }
            '"' | '\'' => {
                let quote = c;
                let mut text = String::new();
                i += 1;
                let mut closed = false;
                while i < chars.len() {
                    let ch = chars[i];
                    if ch == '\\' {
                        if let Some(escaped) = chars.get(i + 1) {
                            text.push(match escaped {
                                'n' => '\n',
                                't' => '\t',
                                'r' => '\r',
                                other => *other,
                            });
                            i += 2;
                            continue;
                        }
                        return Err(syntax(src, i));
                    }
                    if ch == quote {
                        closed = true;
                        i += 1;
                        break;
                    }
                    text.push(ch);
                    i += 1;
                }
                if !closed {
                    return Err(syntax(src, i));
                }
                out.push(Tok::Str(text));
            }
            '=' if next == Some('=') => {
                out.push(Tok::Op("=="));
                i += 2;
            }
            '!' if next == Some('=') => {
                out.push(Tok::Op("!="));
                i += 2;
            }
            '<' if next == Some('=') => {
                out.push(Tok::Op("<="));
                i += 2;
            }
            '>' if next == Some('=') => {
                out.push(Tok::Op(">="));
                i += 2;
            }
            '&' if next == Some('&') => {
                out.push(Tok::Word("and".to_string()));
                i += 2;
            }
            '|' if next == Some('|') => {
                out.push(Tok::Word("or".to_string()));
                i += 2;
            }
            '<' => {
                out.push(Tok::Op("<"));
                i += 1;
            }
            '>' => {
                out.push(Tok::Op(">"));
                i += 1;
            }
            '+' => {
                out.push(Tok::Op("+"));
                i += 1;
            }
            '-' => {
                out.push(Tok::Op("-"));
                i += 1;
            }
            '*' => {
                out.push(Tok::Op("*"));
                i += 1;
            }
            '/' => {
                out.push(Tok::Op("/"));
                i += 1;
            }
            _ if is_word_char(c) => {
                let start = i;
                while i < chars.len() {
                    if is_word_char(chars[i]) {
                        i += 1;
                    } else if chars[i] == '[' {
                        // Consume path indexing segments like `$.items[0].name` as part of the path word,
                        // while leaving list-literal delimiters like `[$.a]` as `LBracket` / `RBracket`.
                        i += 1;
                        while i < chars.len() && chars[i] != ']' {
                            i += 1;
                        }
                        if i < chars.len() && chars[i] == ']' {
                            i += 1;
                        }
                    } else {
                        break;
                    }
                }
                let word: String = chars[start..i].iter().collect();
                match word.as_str() {
                    "true" => out.push(Tok::Lit(Value::Bool(true))),
                    "false" => out.push(Tok::Lit(Value::Bool(false))),
                    "null" => out.push(Tok::Lit(Value::Null)),
                    _ => {
                        if let Ok(n) = word.parse::<f64>() {
                            out.push(Tok::Num(n));
                        } else {
                            out.push(Tok::Word(word));
                        }
                    }
                }
            }
            _ => return Err(syntax(src, i)),
        }
    }
    Ok(out)
}

fn syntax(expr: &str, at: usize) -> KernelError {
    KernelError::ExprSyntax {
        expr: expr.to_string(),
        at,
    }
}

// -------------------------------------------------------------------- parser

struct Parser<'a> {
    tokens: &'a [Tok],
    pos: usize,
    nodes: usize,
    src: String,
}

fn parse(src: &str) -> Result<Node, KernelError> {
    let tokens = lex(src)?;
    if tokens.is_empty() {
        return Err(syntax(src, 0));
    }
    let mut parser = Parser {
        tokens: &tokens,
        pos: 0,
        nodes: 0,
        src: src.to_string(),
    };
    let node = parser.or_expr()?;
    if parser.pos != tokens.len() {
        return Err(syntax(src, parser.pos));
    }
    Ok(node)
}

impl Parser<'_> {
    fn bump(&mut self) -> Option<Tok> {
        let tok = self.tokens.get(self.pos).cloned();
        if tok.is_some() {
            self.pos += 1;
        }
        tok
    }

    fn peek(&self) -> Option<&Tok> {
        self.tokens.get(self.pos)
    }

    fn count(&mut self) -> Result<(), KernelError> {
        self.nodes += 1;
        if self.nodes > MAX_NODES {
            return Err(KernelError::ExpressionTooComplex {
                limit: MAX_NODES,
                expr: self.src.clone(),
            });
        }
        Ok(())
    }

    fn at_word(&self, word: &str) -> bool {
        matches!(self.peek(), Some(Tok::Word(w)) if w == word)
    }

    fn or_expr(&mut self) -> Result<Node, KernelError> {
        let mut left = self.and_expr()?;
        while self.at_word("or") {
            self.pos += 1;
            let right = self.and_expr()?;
            self.count()?;
            left = Node::Binary("or", Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn and_expr(&mut self) -> Result<Node, KernelError> {
        let mut left = self.not_expr()?;
        while self.at_word("and") {
            self.pos += 1;
            let right = self.not_expr()?;
            self.count()?;
            left = Node::Binary("and", Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn not_expr(&mut self) -> Result<Node, KernelError> {
        if self.at_word("not") {
            self.pos += 1;
            let inner = self.not_expr()?;
            self.count()?;
            return Ok(Node::Unary("not", Box::new(inner)));
        }
        self.comparison()
    }

    fn comparison(&mut self) -> Result<Node, KernelError> {
        let left = self.additive()?;
        let op = match self.peek() {
            Some(Tok::Op(op)) if matches!(*op, "==" | "!=" | "<" | "<=" | ">" | ">=") => Some(*op),
            Some(Tok::Word(w)) if w == "in" => Some("in"),
            _ => None,
        };
        let op = match op {
            Some(op) => op,
            None => return Ok(left),
        };
        self.pos += 1;
        let right = self.additive()?;
        self.count()?;
        Ok(Node::Binary(op, Box::new(left), Box::new(right)))
    }

    fn additive(&mut self) -> Result<Node, KernelError> {
        let mut left = self.multiplicative()?;
        loop {
            let op = match self.peek() {
                Some(Tok::Op(op)) if matches!(*op, "+" | "-") => *op,
                _ => break,
            };
            self.pos += 1;
            let right = self.multiplicative()?;
            self.count()?;
            left = Node::Binary(op, Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn multiplicative(&mut self) -> Result<Node, KernelError> {
        let mut left = self.unary()?;
        loop {
            let op = match self.peek() {
                Some(Tok::Op(op)) if matches!(*op, "*" | "/") => *op,
                _ => break,
            };
            self.pos += 1;
            let right = self.unary()?;
            self.count()?;
            left = Node::Binary(op, Box::new(left), Box::new(right));
        }
        Ok(left)
    }

    fn unary(&mut self) -> Result<Node, KernelError> {
        if let Some(Tok::Op("-")) = self.peek() {
            self.pos += 1;
            let inner = self.unary()?;
            self.count()?;
            return Ok(Node::Unary("-", Box::new(inner)));
        }
        self.primary()
    }

    fn primary(&mut self) -> Result<Node, KernelError> {
        let tok = match self.bump() {
            Some(tok) => tok,
            None => return Err(syntax(&self.src, self.pos)),
        };
        let node = match tok {
            Tok::Num(n) => Node::Lit(Value::from(n)),
            Tok::Str(s) => Node::Lit(Value::String(s)),
            Tok::Lit(value) => Node::Lit(value),
            Tok::Word(word) => {
                if matches!(self.peek(), Some(Tok::LParen)) {
                    self.pos += 1;
                    let mut args = Vec::new();
                    if !matches!(self.peek(), Some(Tok::RParen)) {
                        loop {
                            args.push(self.or_expr()?);
                            match self.peek() {
                                Some(Tok::Comma) => {
                                    self.pos += 1;
                                }
                                _ => break,
                            }
                        }
                    }
                    match self.bump() {
                        Some(Tok::RParen) => {}
                        _ => return Err(syntax(&self.src, self.pos)),
                    }
                    Node::Call(word, args)
                } else {
                    // `$.seed_doc_text?` is the optional spelling. The `?` is lexed as part of the
                    // word so a path stays one token; a `?` anywhere but the end is a typo and is
                    // refused below rather than resolved as part of a key.
                    let optional = word.ends_with('?');
                    if !optional && word.contains('?') {
                        return Err(syntax(&self.src, self.pos));
                    }
                    let path = word.trim_end_matches('?');
                    if path.is_empty() {
                        return Err(syntax(&self.src, self.pos));
                    }
                    Node::Path {
                        path: path.to_string(),
                        optional,
                    }
                }
            }
            Tok::LParen => {
                let inner = self.or_expr()?;
                match self.bump() {
                    Some(Tok::RParen) => {}
                    _ => return Err(syntax(&self.src, self.pos)),
                }
                inner
            }
            Tok::LBracket => {
                let mut items = Vec::new();
                if !matches!(self.peek(), Some(Tok::RBracket)) {
                    loop {
                        items.push(self.or_expr()?);
                        match self.peek() {
                            Some(Tok::Comma) => {
                                self.pos += 1;
                            }
                            _ => break,
                        }
                    }
                }
                match self.bump() {
                    Some(Tok::RBracket) => {}
                    _ => return Err(syntax(&self.src, self.pos)),
                }
                Node::List(items)
            }
            _ => return Err(syntax(&self.src, self.pos)),
        };
        self.count()?;
        Ok(node)
    }
}

// ------------------------------------------------------------------- evaluate

fn eval_node(
    node: &Node,
    ctx: &EvalCtx<'_>,
    reads: &mut HashSet<String>,
) -> Result<Value, KernelError> {
    match node {
        Node::Lit(value) => Ok(value.clone()),
        Node::Path { path, optional } => resolve(path, *optional, ctx, reads),
        Node::List(items) => {
            let mut out = Vec::with_capacity(items.len());
            for item in items {
                out.push(eval_node(item, ctx, reads)?);
            }
            Ok(Value::Array(out))
        }
        Node::Unary("not", inner) => Ok(Value::Bool(!truthy(&eval_node(inner, ctx, reads)?))),
        Node::Unary(_, inner) => {
            let value = eval_node(inner, ctx, reads)?;
            let number = as_f64(&value).ok_or_else(|| {
                KernelError::TypeMismatch(format!("cannot negate {value}"))
            })?;
            Ok(number_value(-number))
        }
        Node::Binary(op, left, right) => eval_binary(op, left, right, ctx, reads),
        Node::Call(name, args) => eval_call(name, args, ctx, reads),
    }
}

fn eval_binary(
    op: &str,
    left: &Node,
    right: &Node,
    ctx: &EvalCtx<'_>,
    reads: &mut HashSet<String>,
) -> Result<Value, KernelError> {
    match op {
        "and" => {
            if !truthy(&eval_node(left, ctx, reads)?) {
                return Ok(Value::Bool(false));
            }
            return Ok(Value::Bool(truthy(&eval_node(right, ctx, reads)?)));
        }
        "or" => {
            if truthy(&eval_node(left, ctx, reads)?) {
                return Ok(Value::Bool(true));
            }
            return Ok(Value::Bool(truthy(&eval_node(right, ctx, reads)?)));
        }
        _ => {}
    }

    let a = eval_node(left, ctx, reads)?;
    let b = eval_node(right, ctx, reads)?;

    match op {
        "==" => Ok(Value::Bool(loose_eq(&a, &b))),
        "!=" => Ok(Value::Bool(!loose_eq(&a, &b))),
        "<" | "<=" | ">" | ">=" => {
            let ordering = compare(&a, &b)?;
            let holds = match op {
                "<" => ordering < 0,
                "<=" => ordering <= 0,
                ">" => ordering > 0,
                _ => ordering >= 0,
            };
            Ok(Value::Bool(holds))
        }
        "in" => match &b {
            Value::Array(items) => Ok(Value::Bool(items.iter().any(|item| loose_eq(item, &a)))),
            _ => Err(KernelError::TypeMismatch(format!(
                "`in` needs an array on the right, got {b}"
            ))),
        },
        "+" | "-" | "*" | "/" => {
            let x = as_f64(&a)
                .ok_or_else(|| KernelError::TypeMismatch(format!("`{op}` needs a number, got {a}")))?;
            let y = as_f64(&b)
                .ok_or_else(|| KernelError::TypeMismatch(format!("`{op}` needs a number, got {b}")))?;
            let result = match op {
                "+" => x + y,
                "-" => x - y,
                "*" => x * y,
                _ => {
                    if y == 0.0 {
                        return Err(KernelError::DivisionByZero(format!("{a} / {b}")));
                    }
                    x / y
                }
            };
            Ok(number_value(result))
        }
        other => Err(KernelError::ExprSyntax {
            expr: other.to_string(),
            at: 0,
        }),
    }
}

fn eval_call(
    name: &str,
    args: &[Node],
    ctx: &EvalCtx<'_>,
    reads: &mut HashSet<String>,
) -> Result<Value, KernelError> {
    let arity = |want: usize| -> Result<(), KernelError> {
        if args.len() == want {
            Ok(())
        } else {
            Err(KernelError::TypeMismatch(format!(
                "{name}() takes {want} argument(s), got {}",
                args.len()
            )))
        }
    };

    match name {
        "float" => {
            arity(1)?;
            let value = eval_node(&args[0], ctx, reads)?;
            let number = as_f64(&value).ok_or_else(|| {
                KernelError::TypeMismatch(format!("float() cannot read {value} as a number"))
            })?;
            Ok(number_value(number))
        }
        "int" => {
            arity(1)?;
            let value = eval_node(&args[0], ctx, reads)?;
            let number = as_f64(&value).ok_or_else(|| {
                KernelError::TypeMismatch(format!("int() cannot read {value} as a number"))
            })?;
            Ok(Value::from(number.trunc() as i64))
        }
        "string" => {
            arity(1)?;
            let value = eval_node(&args[0], ctx, reads)?;
            Ok(Value::String(match &value {
                Value::String(s) => s.clone(),
                Value::Null => String::new(),
                Value::Bool(b) => b.to_string(),
                Value::Number(n) => n.to_string(),
                other => serde_json::to_string(other).unwrap_or_default(),
            }))
        }
        "len" => {
            arity(1)?;
            let value = eval_node(&args[0], ctx, reads)?;
            let len = match &value {
                Value::String(s) => s.chars().count(),
                Value::Array(a) => a.len(),
                Value::Object(o) => o.len(),
                other => {
                    return Err(KernelError::TypeMismatch(format!("len() cannot measure {other}")))
                }
            };
            Ok(Value::from(len as u64))
        }
        "is_json" => {
            arity(1)?;
            let value = eval_node(&args[0], ctx, reads)?;
            Ok(Value::Bool(is_valid_json_value(&value)))
        }
        "is_csv" => {
            arity(1)?;
            let value = eval_node(&args[0], ctx, reads)?;
            Ok(Value::Bool(is_valid_csv_value(&value)))
        }
        "not_refusal" => {
            arity(1)?;
            let value = eval_node(&args[0], ctx, reads)?;
            Ok(Value::Bool(!is_model_refusal(&value)))
        }
        other => Err(KernelError::TypeMismatch(format!("unknown function `{other}`"))),
    }
}

/// Strip an optional markdown code fence (e.g. ```` ```json ... ``` ````) around a model output.
pub fn unwrap_code_fence(raw: &str) -> &str {
    let trimmed = raw.trim();
    if let Some(rest) = trimmed.strip_prefix("```") {
        if let Some(nl) = rest.find('\n') {
            let body = &rest[nl + 1..];
            if let Some(end) = body.rfind("```") {
                return body[..end].trim();
            }
            return body.trim();
        }
    }
    trimmed
}

/// True when `value` is a JSON object/array, or a string whose content (unwrapping any ```json fence)
/// parses as a JSON object or array. Rejects plain-text model refusals and empty strings.
pub fn is_valid_json_value(value: &Value) -> bool {
    match value {
        Value::Object(_) | Value::Array(_) => true,
        Value::String(s) => {
            let candidate = unwrap_code_fence(s);
            if candidate.is_empty() {
                return false;
            }
            matches!(
                serde_json::from_str::<Value>(candidate),
                Ok(Value::Object(_)) | Ok(Value::Array(_))
            )
        }
        _ => false,
    }
}

/// True when `value` is a non-empty CSV string with at least a header and one data row containing commas.
pub fn is_valid_csv_value(value: &Value) -> bool {
    let Some(s) = value.as_str() else {
        return false;
    };
    let candidate = unwrap_code_fence(s);
    let lines: Vec<&str> = candidate
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect();
    if lines.len() < 2 {
        return false;
    }
    let header_commas = lines[0].matches(',').count();
    header_commas >= 1 && lines[1..].iter().any(|l| l.matches(',').count() >= 1)
}

/// Heuristic refusal detector for model outputs: catches empty strings and standard LLM inability
/// / missing-input refusals so they cannot masquerade as completed deliverables.
pub fn is_model_refusal(value: &Value) -> bool {
    match value {
        Value::Null => true,
        Value::String(s) => {
            let trimmed = s.trim();
            if trimmed.is_empty() {
                return true;
            }
            let lower = trimmed.to_ascii_lowercase();
            let markers = [
                "i'm unable to",
                "i am unable to",
                "i cannot access",
                "i cannot open",
                "i cannot fulfill",
                "is empty in what you've provided",
                "no input was provided",
                "cannot complete this step because",
            ];
            markers.iter().any(|m| lower.contains(m))
        }
        _ => false,
    }
}

fn resolve(
    path: &str,
    optional: bool,
    ctx: &EvalCtx<'_>,
    reads: &mut HashSet<String>,
) -> Result<Value, KernelError> {
    if let Some(rest) = path.strip_prefix("steps.") {
        let dot = rest
            .rfind('.')
            .ok_or_else(|| KernelError::UnknownPath(path.to_string()))?;
        let coord = StepCoord::parse(&rest[..dot])?;
        let attr = &rest[dot + 1..];
        let record = match ctx.steps.get(&coord) {
            Some(record) => record,
            None if optional => return Ok(Value::Null),
            None => return Err(KernelError::UnknownPath(path.to_string())),
        };
        return Ok(match attr {
            "status" => Value::String(record.status.tag().to_string()),
            "label" => Value::String(record.label.clone()),
            "cost" => match &record.status {
                StepStatus::Done {
                    actual_cost_inr, ..
                } => number_value(*actual_cost_inr),
                _ => Value::Null,
            },
            _ => return Err(KernelError::UnknownPath(path.to_string())),
        });
    }

    if let Some(rest) = path.strip_prefix('$') {
        let rest = rest.strip_prefix('.').unwrap_or(rest);
        if rest.is_empty() {
            return match ctx.root {
                Some(root) => Ok(root.clone()),
                None => Ok(Value::Null),
            };
        }
        return match ctx.root {
            Some(root) => {
                // The head key is still a read: the root here is the merged view of the document's
                // fields and the step's own output, so naming it is what makes an `assert:`
                // counterexample carry the values that decided it.
                let (head, _) = split_head(rest);
                if !head.is_empty() && root.get(head).is_some() {
                    reads.insert(head.to_string());
                }
                walk(root, rest, optional)
            }
            None => {
                let (head, tail) = split_head(rest);
                match ctx.fields.get(head) {
                    Some(field) => {
                        reads.insert(head.to_string());
                        if tail.is_empty() {
                            Ok(field.value.clone())
                        } else {
                            walk(&field.value, tail, optional)
                        }
                    }
                    // `$.key?`: the buyer skipped it. Absent is not an error, and it is not a
                    // read either -- nothing was read, so nothing can taint the output.
                    None if optional => Ok(Value::Null),
                    None => Err(KernelError::UnknownPath(path.to_string())),
                }
            }
        };
    }

    // A bare identifier is a field key, which keeps `when: ready == true` readable.
    let (head, tail) = split_head(path);
    match ctx.fields.get(head) {
        Some(field) => {
            reads.insert(head.to_string());
            if tail.is_empty() {
                Ok(field.value.clone())
            } else {
                walk(&field.value, tail, optional)
            }
        }
        None if optional => Ok(Value::Null),
        None => Err(KernelError::UnknownPath(path.to_string())),
    }
}

fn split_head(path: &str) -> (&str, &str) {
    let end = path.find(['.', '[']).unwrap_or(path.len());
    let head = &path[..end];
    let tail = &path[end..];
    let tail = tail.strip_prefix('.').unwrap_or(tail);
    (head, tail)
}

#[derive(Debug)]
enum Segment {
    Key(String),
    Index(usize),
}

fn segments(rest: &str) -> Result<Vec<Segment>, KernelError> {
    let chars: Vec<char> = rest.chars().collect();
    let mut out = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '[' {
            let start = i + 1;
            let mut j = start;
            while j < chars.len() && chars[j] != ']' {
                j += 1;
            }
            if j >= chars.len() {
                return Err(syntax(rest, i));
            }
            let digits: String = chars[start..j].iter().collect();
            let index = digits
                .trim()
                .parse::<usize>()
                .map_err(|_| syntax(rest, start))?;
            out.push(Segment::Index(index));
            i = j + 1;
            continue;
        }
        let start = i;
        while i < chars.len() && chars[i] != '.' && chars[i] != '[' {
            i += 1;
        }
        if i > start {
            out.push(Segment::Key(chars[start..i].iter().collect()));
        }
        if i < chars.len() && chars[i] == '.' {
            i += 1;
        }
    }
    Ok(out)
}

fn walk(base: &Value, rest: &str, optional: bool) -> Result<Value, KernelError> {
    let mut current = base.clone();
    for segment in segments(rest)? {
        current = match (segment, &current) {
            (Segment::Key(key), Value::Object(map)) => map.get(&key).cloned().unwrap_or(Value::Null),
            (Segment::Index(index), Value::Array(items)) => {
                items.get(index).cloned().unwrap_or(Value::Null)
            }
            (_, Value::Null) if optional => return Ok(Value::Null),
            (Segment::Key(_), _) if optional => return Ok(Value::Null),
            (Segment::Index(_), _) if optional => return Ok(Value::Null),
            (Segment::Key(key), other) => {
                return Err(KernelError::TypeMismatch(format!(
                    "`{key}` is not a field of {other}"
                )))
            }
            (Segment::Index(index), other) => {
                return Err(KernelError::TypeMismatch(format!(
                    "[{index}] is not an index into {other}"
                )))
            }
        };
    }
    Ok(current)
}

// ------------------------------------------------------------------- helpers

fn as_f64(value: &Value) -> Option<f64> {
    let n = match value {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        _ => None,
    }?;
    n.is_finite().then_some(n)
}

/// Keep integers as integers so a round-trip through JSON does not turn `3` into `3.0`.
fn number_value(value: f64) -> Value {
    if !value.is_finite() {
        return Value::Null;
    }
    if value.fract() == 0.0 && value.abs() < 9.0e15 {
        Value::from(value as i64)
    } else {
        Value::from(value)
    }
}

fn loose_eq(a: &Value, b: &Value) -> bool {
    // Never coerce Bool to f64 in equality: prevents non-transitive `"1" == 1 == true` != `"1" == true`.
    if !matches!(a, Value::Bool(_)) && !matches!(b, Value::Bool(_)) {
        if let (Some(x), Some(y)) = (as_f64(a), as_f64(b)) {
            if matches!(a, Value::Number(_)) || matches!(b, Value::Number(_)) {
                return x == y;
            }
        }
    }
    a == b
}

fn compare(a: &Value, b: &Value) -> Result<i32, KernelError> {
    if let (Value::Number(_), Value::Number(_)) = (a, b) {
        let x = as_f64(a).unwrap_or(0.0);
        let y = as_f64(b).unwrap_or(0.0);
        return Ok(if x < y {
            -1
        } else if x > y {
            1
        } else {
            0
        });
    }
    if let (Value::String(x), Value::String(y)) = (a, b) {
        return Ok(match x.cmp(y) {
            std::cmp::Ordering::Less => -1,
            std::cmp::Ordering::Equal => 0,
            std::cmp::Ordering::Greater => 1,
        });
    }
    Err(KernelError::TypeMismatch(format!(
        "cannot order {a} against {b}"
    )))
}
