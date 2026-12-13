# Dry-run preview — run-20261213T220113Z-589825

- source_ref: `confluence:589825@v2` (Draft), snapshotToken `v:2` — без изменений
- scope: Gate 1 not_passed; ready REQ: REQ-002, REQ-004, REQ-005, REQ-007, REQ-009, REQ-011, REQ-013, REQ-014, REQ-015, REQ-016
- targets: Jira `KAN`, Qase `TESTAI`
- generated_at: 2026-12-13T19:05:54Z
- **Планируемых операций: 0** (batch_hash пустого набора: `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945`)

## Результат reconciliation

| Система | Существующие сущности | Покрытые REQ |
|---|---|---|
| Jira KAN | KAN-1…KAN-11 (11 задач) | REQ-001, REQ-002, REQ-004, REQ-005, REQ-007, REQ-009, REQ-011, REQ-013, REQ-014, REQ-015, REQ-016 |
| Qase TESTAI | сьюты 1–9, кейсы 1–40 | REQ-001, REQ-002, REQ-004, REQ-005, REQ-007, REQ-009, REQ-011, REQ-013, REQ-014, REQ-015, REQ-016 |

## Карта покрытия ready REQ → существующие сущности

| REQ | Jira | Qase suite | Qase cases | Вердикт для новой записи |
|---|---|---|---|---|
| REQ-002 | KAN-2 | 1 | 4-7 | duplicate |
| REQ-004 | KAN-3 | 2 | 8-10 | duplicate |
| REQ-005 | KAN-4 | 3 | 11-17 | duplicate |
| REQ-007 | KAN-5 | 5 | 22-23 | duplicate |
| REQ-009 | KAN-6 | 4 | 18-21 | duplicate |
| REQ-011 | KAN-7 | 6 | 24-27 | duplicate |
| REQ-013 | KAN-8 | 7 | 28-31 | duplicate |
| REQ-014 | KAN-9 | 8 | 32-33 | duplicate |
| REQ-015 | KAN-10 | 8 | 34-38 | duplicate |
| REQ-016 | KAN-11 | 9 | 39-40 | duplicate |

## Заблокированные REQ (записи невозможны до ответов PO)

| REQ | Статус | Issues |
|---|---|---|
| REQ-001 | ambiguous | ISS-001 |
| REQ-003 | conflict | ISS-002, ISS-003 |
| REQ-006 | ambiguous | ISS-004 |
| REQ-008 | conflict | ISS-005, ISS-009 |
| REQ-010 | conflict | ISS-006 |
| REQ-012 | incomplete | ISS-007, ISS-008 |

## Вывод

Любая create-операция по ready REQ создала бы дубль: 10 задач Jira и 15 сьютов/кейсов уже существуют.
По решению пользователя (APPR-1 от 2026-12-13T19:05:54Z) записи не выполнялись, run закрывается со ссылкой на существующие сущности.
