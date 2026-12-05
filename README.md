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

Account emails (invitations, login details) are sent in the background by
Celery, with retries for temporary failures. Each teacher, student and guardian
page shows whether the last account email was queued, handed to the mail
server, or failed and why. Admins can always share access directly (WhatsApp,
QR code, copy) without email.

For mail to actually arrive rather than land in spam:

1. **Use a transactional email service** (Brevo, Mailgun, Amazon SES,
   Postmark) instead of a personal Gmail account. Gmail limits daily sends and
   rewrites the sender address.
2. **Send from your own domain** and add the service's **SPF** and **DKIM**
   DNS records for it (each provider has a step-by-step guide). Add a DMARC
   record (`v=DMARC1; p=none;` to start).
3. **Keep the From address on the domain the SMTP account sends for.**
   `manage.py check` warns about a mismatch in the platform settings, and the
   school email settings card warns about one in a school's own SMTP settings.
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
