# Katkı rehberi

Değişiklikleri küçük ve test edilebilir tutun. Vergi oranı, eşik veya mevzuat
iddiası ekleniyorsa birincil resmî GİB kaynağını ve yürürlük tarihini veri modeline
ekleyin; blog veya ikincil özetleri normatif kaynak olarak kullanmayın.

Göndermeden önce:

```powershell
uv sync --native-tls --extra dev
uv run ruff check .
uv run mypy src
uv run pytest --cov=vergi_mcp
```

Kişisel veri içeren gerçek faturaları fixture olarak repoya eklemeyin. Sentetik ve
maskelemiş örnekler kullanın.
