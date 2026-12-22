# Türkiye Vergi MCP

[ Türkçe rehber ](README.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

Use the MCP server to search Turkish Revenue Administration (GİB) documents and retrieve tax deadlines. The standalone invoice checker works locally with UBL-TR XML, CSV and XLSX files. You can try it without an MCP client, an API key or a real invoice.

## Check two sample invoices

Install [uv](https://docs.astral.sh/uv/) and Git. The project supports Python 3.11 through 3.14.

```sh
git clone --branch v1.0.0 https://github.com/BrkAzmn/vergiMcp.git
cd vergiMcp
uv run --locked vergi-fatura examples/ornek.csv
uv run --locked vergi-fatura examples/hatali.csv --json
```

The first run downloads dependencies. The first example passes. The second deliberately returns exit code 1. Look for `KDV_ARITHMETIC_MISMATCH` at `row[2]/vat_amount`. The row specifies 20% of 100.00, but reports 19.00.

Use `--json` for automation. Exit code 0 means no errors were found, 1 means the report contains errors, and 2 means the check could not run. Read reports from stdout and input errors from stderr.

By default the checker reads files only under the working directory. Set `VERGI_MCP_ALLOWED_INPUT_DIRS` in a local `.env` file to restrict access to specific folders, separated by semicolons. Review reports for sensitive information before sharing. These checks cover arithmetic and selected fields. They do not certify official acceptance or verify digital signatures.

## Connect an MCP client

Set the command to `uv` and the arguments to `--directory /absolute/path/to/vergiMcp run --locked vergi-mcp`. Replace the path with your local checkout. Try `saglik_kontrolu` to check server health. See the [tool list](README.md#sunulan-mcp-araçları) for more options.

## Report an issue

[Open an issue](https://github.com/BrkAzmn/vergiMcp/issues/new) with the command, Python version, expected result and actual result. Use synthetic examples only. Keep real invoices, identifiers and private configuration out of public reports.
