# Frontegg Tenant Bulk Delete

Bulk delete Frontegg tenants based on name matching with exclusion lists.

## Setup

```bash
pip install requests python-dotenv
cp .env.example .env  # Edit with your credentials
```

## Configuration

Edit `.env`:
- `TENANT_NAMES_TO_DELETE` - Delete tenants with these exact names (if empty, deletes ALL except protected)
- `EXCEPTION_TENANT_NAMES` - Never delete tenants with these names
- `EXCEPTION_TENANT_IDS` - Never delete tenants with these IDs

## Usage

```bash
# Dry run (see what would be deleted)
python3 app.py

# Actually delete tenants (no confirmation required)
python app.py --execute

# Override from command line
python app.py --delete-names mycompany testaccount --exclude-names ClientX --exclude-ids uuid-here
```

## Examples

Delete ALL tenants except protected ones:
```
TENANT_NAMES_TO_DELETE=
EXCEPTION_TENANT_NAMES=ClientX,custom login box
EXCEPTION_TENANT_IDS=36ad8775-ea37-4b60-8032-8738af07be87
```

Delete only specific tenants (by name):
```
TENANT_NAMES_TO_DELETE=mycompany,roy,test
EXCEPTION_TENANT_NAMES=ClientX
EXCEPTION_TENANT_IDS=36ad8775-ea37-4b60-8032-8738af07be87
```

## Safety

- Defaults to dry-run mode
- Logs all actions to `deletion_report.log`
- Supports three levels of protection (names to delete, exception names, exception IDs)