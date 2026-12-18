# Credit Card Telegram Watcher

A small, dependency-free Python tool that tracks credit cards, installment
plans and loans, and sends a Telegram reminder at 7 AM when something is due.

Built for my own use to manage several Philippine credit cards. This repo is
the code only — my real card data is not included. `cards.example.json` shows
the data shape with made-up values.

## What it does

- **Daily due check** (`due_check.py`): reads `cards.json`, works out what is
  due in the next 7 days, and messages Telegram. Stays quiet when nothing is due.
- **Record a payment** (`pay.py`): `python3 pay.py 1234 5000` matches a card by
  alias, updates its balance and logs the payment.
- **Loans** (`loan.py`): add and edit fixed monthly loans.
- **Weekly plan** (`week.py`): splits weekly pay across what's due, minimums
  first, surplus to the most expensive debt.
- **Statement import** (`statement.py`): parses a pasted statement into the
  card's balance, minimum and due date.
- **Installment maths** (`instl.py`): amortising, add-on, zero-percent plans.
- **Safe writes** (`state.py`): atomic save with a backup, since several
  scripts write the same file.

## Design choices

- Standard library only, no network reads, no AI call in the reminder path,
  so the 7 AM message cannot fail for an interesting reason.
- `run.sh` is idempotent per day: launchd fires at 07:00 and on login, so a day
  the Mac was off still gets its reminder, but never twice.
- A failed send is not stamped, so it retries at the next login.
- `telegram-daemon.sh` keeps a Claude Code session with a Telegram channel
  alive under `screen`, so payments can be recorded by chatting with the bot.

## Setup

```bash
cp cards.example.json cards.json         # then fill in your cards
echo "TELEGRAM_BOT_TOKEN=..." > ~/.claude/channels/telegram/.env
python3 due_check.py --dry-run --force   # preview the message
```

Schedule with the sample plists in `launchd/` (replace `/Users/YOU`).
