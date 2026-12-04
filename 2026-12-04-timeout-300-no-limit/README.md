# Откуда берётся таймаут 300: LLM не думает, она предсказывает

Статья: `article.md`. Опубликована на [hermes-agent.ru](https://hermes-agent.ru/news/otkuda-beretsya-timeout-300/). Исходник: [https://github.com/NikolayGusev-astra/channel-materials](https://github.com/NikolayGusev-astra/channel-materials/tree/master/2026-12-04-timeout-300-no-limit).

## Скилл no-limit

`harness/skill/no-limit/` — скилл для агента: за каждым лимитом в коде названная причина. Сканер `scripts/limit-scan.py` находит числа без причины, гейт `--staged --fail-on bare` не пропускает коммит с голым лимитом.

Установка: скопировать папку `no-limit` в каталог скиллов агента (`~/.hermes/skills/software-development/no-limit` или аналог).

Самопроверка после установки:

```
python3 scripts/limit-scan.py assets/fixture_bare.py --fail-on bare; echo $?    # 1
python3 scripts/limit-scan.py assets/fixture_argued.py --fail-on bare; echo $?  # 0
```

Лицензия скилла: MIT.
