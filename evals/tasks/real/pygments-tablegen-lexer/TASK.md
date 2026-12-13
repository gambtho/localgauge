# TableGen lexer

Add a lexer for LLVM's TableGen language: a `TableGenLexer` class named `TableGen` in a new module `pygments/lexers/tablegen.py`, with the aliases `tablegen` and `td` and the filename pattern `*.td`. Register it in the lexer mapping so lookups by alias and by filename find it, and list `TableGen` under "New lexers" for the unreleased 2.19.0 version in `CHANGES`.

Tokens:

- `//` comments to the end of the line are `Comment.Single`. `/* ... */` comments are `Comment.Multiline` and nest. `#define`, `#ifdef`, `#ifndef`, `#else` and `#endif` are `Comment.Preproc`.
- The words `assert`, `class`, `code`, `def`, `defm`, `defset`, `defvar`, `dump`, `else`, `field`, `foreach`, `if`, `in`, `include`, `let`, `multiclass` and `then` are `Keyword`. `true` and `false` are `Keyword.Constant`. `bit`, `bits`, `dag`, `int`, `list` and `string` are `Keyword.Type`.
- Bang operators such as `!add`, `!if` and `!strconcat` are `Operator`, as one token each.
- Identifiers are `Name` and may start with digits (`1X` is one name). `$name` is `Name.Variable`. Binary (`0b1010`) and hexadecimal (`0x1F`) literals are `Number.Bin` and `Number.Hex`, and other integers are `Number.Integer`.
- Double-quoted strings are `String`, and their backslash escapes are `String.Escape`.
- A code block `[{ ... }]` holds C++. Its `[{` and `}]` delimiters are `Punctuation`, and the text between them is lexed with the C++ lexer. A `}` inside the block that isn't followed by `]` is part of the C++.
- Other punctuation is `Punctuation`, and whitespace is `Whitespace`.

Valid TableGen must not produce error tokens. Every input must finish lexing and the tokens must reproduce it, including input that ends inside a code block, string or comment.

Change only `pygments/lexers/tablegen.py`, `pygments/lexers/_mapping.py` and `CHANGES`.

Run the focused check with:

```bash
python3 -B localgauge_visible_test.py
```
