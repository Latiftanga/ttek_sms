# TTEK SMS — School Management System

A multi-tenant school management system built with Django.

---

## Local Development Setup

### Prerequisites

- Docker & Docker Compose

### Start the dev server

```bash
docker compose up -d
```

The app will be available at `http://localhost:8000`.

On first start the entrypoint automatically runs migrations and sets up the public tenant.

---

## First-Time Platform Setup

### 1. Create the superuser

```bash
docker compose exec web python manage.py setup_public_tenant \
  --email admin@localhost \
  --password Admin@2026
```

### 2. Create a school (tenant)

Log into the Django admin at `http://localhost:8000/admin/` with the superuser credentials and create a **School** entry, e.g.:

| Field | Basic school example | SHS example |
|---|---|---|
| Name | Demo Basic School | Demo SHS |
| Schema name | `basic` | `shs` |
| Short name | DBS | DSHS |
| Primary domain | `basic.localhost` | `shs.localhost` |

### 3. Seed the school with demo data

**Basic school:**
```bash
docker compose exec web python manage.py populate_basic_demo_data "Demo Basic School"
```

**SHS:**
```bash
docker compose exec web python manage.py populate_shs_demo_data "Demo SHS"
```

You can also control how many students are generated per class:
```bash
docker compose exec web python manage.py populate_basic_demo_data "Demo Basic School" --students-per-class 15
```

---

## Default Demo Credentials

After seeding, access the school at `http://<domain>:8000` (e.g. `http://basic.localhost:8000`).

| Role | Email | Password |
|---|---|---|
| School Admin | `admin@<domain>` | `Demo@2026` |
| Teachers | `firstname.lastname@<domain>` | `Teacher@2026` |

Example for a school with domain `basic.localhost`:
- Admin: `admin@basic.localhost` / `Demo@2026`
- Teacher: `kwame.asante@basic.localhost` / `Teacher@2026`

---

## Resetting a Password

**Superuser (platform admin):**
```bash
docker compose exec web python manage.py changepassword <username>
```

**Find superuser usernames:**
```bash
docker compose exec web python manage.py shell -c \
  "from django.contrib.auth import get_user_model; [print(u.username, u.email) for u in get_user_model().objects.filter(is_superuser=True)]"
```

---

## Email delivery

**By default the platform sends every school's email**, through the account
in `.env.prod` (`EMAIL_HOST`, `DEFAULT_FROM_EMAIL`). Each email shows the
school's name - `"Willgif School" <noreply@your-domain.com>` - and replies go
to the school's own email address (the School's `email`). Schools have
nothing to set up, and changing a school's own email password never affects
the system.

A school can still choose to **send from its own account** (Settings > Email >
"Send from our own email account", e.g. Gmail with an app password). Those app
passwords stop working whenever the account password changes, so if the
school's account is rejected the email is sent by the platform instead, and the
school's admins get a notification and a warning on the email settings card.
"Send test email" tests the school's own account without that fallback.

Account emails (invitations, login details) are sent in the background by
Celery, with retries for temporary failures. Each teacher, student and guardian
page shows whether the last account email was queued, handed to the mail
server, or failed and why. Admins can always share access directly (WhatsApp,
SMS, QR code, printed login slips) without email.

Setting up the platform account (once, for all schools):

1. **Use a transactional email service** (e.g. Brevo, Amazon SES, Postmark,
   Mailgun) rather than a personal Gmail account, which limits daily sends and
   whose app password breaks when its password changes.
2. **Authenticate your domain with it:** add the **SPF** and **DKIM** DNS records
   the service gives you, plus a DMARC record (`v=DMARC1; p=none;` to start).
3. **Set `DEFAULT_FROM_EMAIL` to an address on that domain**
   (`manage.py check` warns if it doesn't match the SMTP login's domain).
4. Make sure the **Celery worker** is running; emails stuck in the queue are
   flagged on the account pages after 20 minutes.

---

## Useful Commands

```bash
# List all tenant schools
docker compose exec web python manage.py shell -c \
  "from schools.models import School; [print(s.schema_name, '|', s.name) for s in School.objects.exclude(schema_name='public')]"

# Run migrations
docker compose exec web python manage.py migrate_schemas --shared
docker compose exec web python manage.py migrate_schemas --tenant

# Open a Django shell
docker compose exec web python manage.py shell

# View logs
docker compose logs -f web
```
