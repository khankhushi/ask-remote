# askremote

[![tests](https://github.com/khankhushi/ask-remote/actions/workflows/tests.yml/badge.svg)](https://github.com/khankhushi/ask-remote/actions/workflows/tests.yml)

askremote helps you find a remote job at a company in another country. Each morning it picks the roles you fit best, builds a resume for each one, and writes the messages to send. Office roles that fit well stay in the list, and askremote helps you ask for them to be remote.

![A remote proposal for an office role](docs/remote-proposal.png)

## Features

- Daily picks from Remotive, RemoteOK, Himalayas, Jobicy, Hacker News "Who is hiring", the YC jobs board and the company career pages you list. LinkedIn can be added too (see below).
- Filters you control: years of experience, job titles, posting age, full-time only, companies to skip.
- Remote roles rank first. Office roles that fit well still appear, up to two a day, each with an estimate of how likely a remote ask is to work.
- A time-zone check that works out how much of the company's working day you can cover, such as "6 hours: 09:00-15:00 your time, 14:00-20:00 mine".
- Remote roles the company is already hiring for, so your pitch can point to them.
- A one-page remote proposal for each office role, with your hours next to theirs, how you'll keep them updated, employment through Deel or Remote.com, and a paid trial offer.
- A resume for each role, built from yours. The bullets and skills that match the posting move to the top, and you see which of the posting's keywords your resume is missing.
- An apply kit for each role: cover note, founder message, recruiter message, remote pitch and screening answers, from templates you can change.
- Links to the founder and to people at the company who share your past employer or college.
- An applications log that shows which approach gets you replies: applying through the portal, messaging the founder, or a referral.
- A weekly company radar that ranks companies, checks for recent funding and drafts founder emails with follow-ups.

## Setup

You need Python 3.9 or newer and `pdflatex`. [TinyTeX](https://yihui.org/tinytex/) is enough.

```bash
git clone https://github.com/khankhushi/ask-remote
cd ask-remote
cp profile.example.json profile.json
cp templates/resume.example.tex templates/resume.tex
```

Fill in `profile.json` with your details and filters, put your resume into `templates/resume.tex` (Jake's Resume format, one page), and set `resume.template_tex` to that file. `profile.example.json` shows every setting.

LinkedIn is off by default because its terms don't allow automated collection. If you're comfortable with that, set `linkedin.enabled` to `true` in your profile. It only reads the public job pages, slowly, and never logs in.

## Usage

```bash
python3 daily.py find        # pick today's roles
python3 daily.py resumes     # build a resume for each
python3 daily.py kits        # write the apply kits and pages
python3 daily.py all         # all three
```

Log each application so it isn't suggested again:

```bash
python3 daily.py applied "Acme" --channel "founder DM"
python3 daily.py applied "Acme" --status replied
python3 daily.py applied "Globex" --role "Frontend Engineer" --remote-ask asked
python3 daily.py apps
```

Run the tests with `python3 -m unittest discover -s tests -t .`

To run it every morning, use `scripts/askremote.daily.plist.example` on a Mac, or this cron line on Linux:

```
0 9 * * * /path/to/ask-remote/scripts/run.sh
```

Company radar:

```bash
python3 radar.py fetch          # rank companies and write report.html
python3 radar.py draft "Acme"   # founder email and two follow-ups
python3 radar.py due            # follow-ups due today
python3 radar.py prep "Acme"    # interview prep sheet
```

## What you get

The scripts create an `output/` folder the first time you run them. It isn't part of the repo, and everything in it opens in your browser.

![The daily list](docs/daily-list.png)

![An apply kit](docs/apply-kit.png)

- `START HERE.html`: today's roles and earlier ones.
- One folder per role, with `Apply kit.html`, the resume as a PDF and its LaTeX source.
- `Remote proposal.html` in each office role's folder. Print it to PDF to attach it.
- `My applications.html`: your log and reply rates.
- `Remote playbook.html`: where to look, who to reach, and a daily routine.

## License

MIT. The resume template is [Jake's Resume](https://github.com/jakegut/resume), also MIT.
