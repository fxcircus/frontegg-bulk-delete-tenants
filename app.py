import os
import json
import time
import requests
from typing import List, Dict, Optional, Any
from enum import Enum
import logging
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Load default configuration from environment
def load_list_from_env(env_var: str, default: List[str] = None) -> List[str]:
    """Load a comma-separated list from environment variable."""
    value = os.environ.get(env_var, '')
    if value:
        return [item.strip() for item in value.split(',') if item.strip()]
    return default or []

# CONFIGURATION: Load from environment variables
TENANT_NAMES_TO_DELETE = load_list_from_env('TENANT_NAMES_TO_DELETE', [])
EXCEPTION_TENANT_NAMES = load_list_from_env('EXCEPTION_TENANT_NAMES', [])
EXCEPTION_TENANT_IDS = load_list_from_env('EXCEPTION_TENANT_IDS', [])


class OutputMode(Enum):
    FULL = "full"
    COMPACT = "compact"


class Region(Enum):
    US = "US"
    EU = "EU"
    AP = "AP"


class TenantBulkDeleter:
    """Deletes tenants from Frontegg API based on name matching and exclusion lists."""
    
    API_URLS = {
        Region.US: "https://api.us.frontegg.com",
        Region.EU: "https://api.frontegg.com",
        Region.AP: "https://api.ap.frontegg.com"
    }
    
    def __init__(self):
        # Load configuration from environment variables
        self.client_id = os.environ.get('FRONTEGG_CLIENT_ID', '')
        self.api_token = os.environ.get('FRONTEGG_API_TOKEN', '')
        self.region = Region(os.environ.get('FRONTEGG_REGION', 'EU'))
        
        # Rate limiting configuration
        self.rate_limit_delay = float(os.environ.get('RATE_LIMIT_DELAY', '0.5'))  # seconds
        self.max_retries = int(os.environ.get('MAX_RETRIES', '3'))
        self.page_size = int(os.environ.get('PAGE_SIZE', '200'))
        
        # Validate required configuration
        if not self.client_id or not self.api_token:
            raise ValueError("FRONTEGG_CLIENT_ID and FRONTEGG_API_TOKEN must be set")
        
        self.api_url = self.API_URLS[self.region]
        self.default_headers = {
            "accept": "application/json",
            "content-type": "application/json"
        }
        self.bearer_token = None
    
    def _call_api_with_retry(self, method: str, url: str, payload: Dict = None, 
                             headers: Dict = None, retry_count: int = 0) -> Optional[Dict]:
        """Make API call with exponential backoff retry logic."""
        if headers is None:
            headers = self.default_headers.copy()
        
        try:
            # Apply rate limiting
            time.sleep(self.rate_limit_delay)
            
            logger.debug(f"API Call: {method} {url}")
            
            if method == "GET":
                response = requests.get(url, headers=headers)
            elif method == "DELETE":
                response = requests.delete(url, headers=headers)
            else:
                response = requests.post(url, json=payload, headers=headers)
            
            if response.status_code == 429:  # Rate limited
                if retry_count < self.max_retries:
                    wait_time = (2 ** retry_count) * self.rate_limit_delay
                    logger.warning(f"Rate limited. Waiting {wait_time} seconds before retry...")
                    time.sleep(wait_time)
                    return self._call_api_with_retry(method, url, payload, headers, retry_count + 1)
                else:
                    logger.error("Max retries reached for rate limiting")
                    raise Exception("Max retries reached for rate limiting")
            
            # For DELETE requests, 200/204 with no content is success
            if method == "DELETE" and response.status_code in [200, 204]:
                return {"success": True}
            
            response.raise_for_status()
            
            # Some endpoints return no content
            if response.status_code == 204 or not response.content:
                return {"success": True}
            
            return response.json()
            
        except requests.exceptions.RequestException as e:
            logger.error(f"API request failed: {e}")
            if retry_count < self.max_retries:
                wait_time = (2 ** retry_count) * self.rate_limit_delay
                logger.info(f"Retrying after {wait_time} seconds...")
                time.sleep(wait_time)
                return self._call_api_with_retry(method, url, payload, headers, retry_count + 1)
            raise
    
    def authenticate(self) -> str:
        """Authenticate with Frontegg and get vendor JWT token."""
        logger.info("Authenticating with Frontegg...")
        
        response = self._call_api_with_retry(
            "POST",
            f"{self.api_url}/auth/vendor/",
            {"clientId": self.client_id, "secret": self.api_token}
        )
        
        if not response or 'token' not in response:
            raise Exception("Failed to authenticate with Frontegg")
        
        self.bearer_token = response['token']
        logger.info("Authentication successful")
        return self.bearer_token
    
    def get_all_tenants(self) -> List[Dict[str, Any]]:
        """Retrieve all tenants with pagination support."""
        if not self.bearer_token:
            self.authenticate()
        
        logger.info("Fetching tenants...")
        
        headers = {
            **self.default_headers,
            "authorization": f"Bearer {self.bearer_token}"
        }
        
        all_tenants = []
        
        # Initial request
        url = f"{self.api_url}/tenants/resources/tenants/v2?_limit={self.page_size}"
        response = self._call_api_with_retry("GET", url, headers=headers)
        
        if not response:
            return []
        
        all_tenants.extend(response.get('items', []))
        next_link = response.get('_links', {}).get('next', '')
        
        # Pagination
        while next_link:
            logger.info(f"Fetching next page... (Total tenants so far: {len(all_tenants)})")
            # Construct pagination URL properly
            if next_link.startswith('?'):
                url = f"{self.api_url}/tenants/resources/tenants/v2{next_link}"
            elif next_link.startswith('&'):
                url = f"{self.api_url}/tenants/resources/tenants/v2?_limit={self.page_size}{next_link}"
            elif next_link.startswith('/'):
                # Frontegg returns path starting with /
                url = f"{self.api_url}/tenants/resources/tenants/v2{next_link}"
            else:
                # Frontegg sometimes returns just the query params without ? or &
                url = f"{self.api_url}/tenants/resources/tenants/v2?{next_link}"
            response = self._call_api_with_retry("GET", url, headers=headers)
            
            if not response:
                break
            
            all_tenants.extend(response.get('items', []))
            next_link = response.get('_links', {}).get('next', '')
        
        logger.info(f"Total tenants fetched: {len(all_tenants)}")
        return all_tenants
    
    def filter_tenants_to_delete(self, tenants: List[Dict[str, Any]], 
                                 names_to_delete: List[str],
                                 exception_names: List[str],
                                 exception_ids: List[str]) -> List[Dict[str, Any]]:
        """Filter tenants based on deletion and exception criteria.
        
        Args:
            tenants: List of all tenants
            names_to_delete: List of tenant names to delete (exact match). If empty, delete all except exceptions.
            exception_names: List of tenant names to never delete (exact match)
            exception_ids: List of tenant IDs to never delete
        """
        tenants_to_delete = []
        protected_tenants = []
        
        # Normalize lists for case-insensitive comparison
        names_to_delete_lower = [name.lower() for name in names_to_delete] if names_to_delete else []
        exception_names_lower = [name.lower() for name in exception_names] if exception_names else []
        exception_ids_lower = [id.lower() for id in exception_ids] if exception_ids else []
        
        for tenant in tenants:
            tenant_name = tenant.get('name', '')
            tenant_id = tenant.get('tenantId', '')
            
            # Check if this tenant ID is in the exception list (never delete these)
            if tenant_id.lower() in exception_ids_lower:
                protected_tenants.append(f"{tenant_name} (ID: {tenant_id})")
                logger.debug(f"Protecting tenant {tenant_name} (ID in exception list)")
                continue
            
            # Check if this tenant name is in the exception list (never delete these)
            if tenant_name.lower() in exception_names_lower:
                protected_tenants.append(f"{tenant_name} (ID: {tenant_id})")
                logger.debug(f"Protecting tenant {tenant_name} (name in exception list)")
                continue
            
            # If names_to_delete is empty, delete all non-protected tenants
            # Otherwise, only delete if name matches the list
            if not names_to_delete_lower:
                # Delete all except protected ones
                tenants_to_delete.append(tenant)
                logger.debug(f"Marking tenant {tenant_name} for deletion (delete all mode)")
            elif tenant_name.lower() in names_to_delete_lower:
                # Only delete if name matches
                tenants_to_delete.append(tenant)
                logger.debug(f"Marking tenant {tenant_name} for deletion (name matches)")
        
        if protected_tenants:
            logger.info(f"Protected {len(protected_tenants)} tenants from deletion")
        
        logger.info(f"Found {len(tenants_to_delete)} tenants to delete")
        return tenants_to_delete
    
    def delete_tenant(self, tenant_id: str) -> bool:
        """Delete a single tenant by ID."""
        if not self.bearer_token:
            self.authenticate()
        
        headers = {
            **self.default_headers,
            "authorization": f"Bearer {self.bearer_token}"
        }
        
        url = f"{self.api_url}/tenants/resources/tenants/v1/{tenant_id}"
        
        try:
            response = self._call_api_with_retry("DELETE", url, headers=headers)
            return response and response.get('success', False)
        except Exception as e:
            logger.error(f"Error deleting tenant {tenant_id}: {e}")
            return False
    
    def format_output(self, tenants: List[Dict[str, Any]], mode: OutputMode) -> Any:
        """Format output based on selected mode."""
        if mode == OutputMode.COMPACT:
            # Compact mode: just name and tenant ID
            compact_output = []
            for tenant in tenants:
                compact_output.append({
                    "tenantId": tenant.get("tenantId"),
                    "name": tenant.get("name"),
                    "createdAt": tenant.get("createdAt")
                })
            return compact_output
        else:
            # Full mode: return all tenant data
            return tenants
    
    def run(self, output_mode: OutputMode = OutputMode.FULL, dry_run: bool = True, 
            names_to_delete: List[str] = None, 
            exception_names: List[str] = None,
            exception_ids: List[str] = None) -> Dict[str, Any]:
        """Main execution method.
        
        Args:
            output_mode: Output format mode
            dry_run: If True, only shows what would be deleted without actually deleting
            names_to_delete: List of tenant names to delete (exact match)
            exception_names: List of tenant names to never delete
            exception_ids: List of tenant IDs to never delete
        """
        try:
            # Use global config if not provided
            if names_to_delete is None:
                names_to_delete = TENANT_NAMES_TO_DELETE
            if exception_names is None:
                exception_names = EXCEPTION_TENANT_NAMES
            if exception_ids is None:
                exception_ids = EXCEPTION_TENANT_IDS
            
            if names_to_delete:
                logger.info(f"Tenant names to delete: {', '.join(names_to_delete)}")
            else:
                logger.info(f"Delete mode: DELETE ALL TENANTS (except protected)")
            logger.info(f"Exception tenant names: {', '.join(exception_names) if exception_names else 'None'}")
            logger.info(f"Exception tenant IDs: {', '.join(exception_ids) if exception_ids else 'None'}")
            
            # Authenticate
            self.authenticate()
            
            # Get all tenants
            all_tenants = self.get_all_tenants()
            
            # Filter tenants to delete
            tenants_to_delete = self.filter_tenants_to_delete(
                all_tenants, names_to_delete, exception_names, exception_ids
            )
            
            # Format output for preview
            formatted_output = self.format_output(tenants_to_delete, output_mode)
            
            deleted_count = 0
            failed_deletions = []
            
            if not dry_run and tenants_to_delete:
                logger.info(f"Starting deletion of {len(tenants_to_delete)} tenants...")
                for tenant in tenants_to_delete:
                    tenant_id = tenant.get('tenantId')
                    tenant_name = tenant.get('name')
                    
                    if tenant_id:
                        logger.info(f"Deleting tenant: {tenant_name} (ID: {tenant_id})")
                        if self.delete_tenant(tenant_id):
                            deleted_count += 1
                            logger.info(f"Successfully deleted: {tenant_name}")
                        else:
                            failed_deletions.append({
                                "tenantId": tenant_id,
                                "name": tenant_name
                            })
                            logger.error(f"Failed to delete: {tenant_name}")
            
            return {
                "success": True,
                "dry_run": dry_run,
                "names_to_delete": names_to_delete,
                "exception_names": exception_names,
                "exception_ids": exception_ids,
                "total_tenants": len(all_tenants),
                "tenants_to_delete_count": len(tenants_to_delete),
                "deleted_count": deleted_count if not dry_run else 0,
                "failed_deletions": failed_deletions,
                "mode": output_mode.value,
                "data": formatted_output
            }
            
        except Exception as e:
            logger.error(f"Error in tenant deletion process: {e}")
            return {
                "success": False,
                "error": str(e)
            }


def lambda_handler(event, context):
    """AWS Lambda handler function."""
    # Context is provided by AWS Lambda but not used in this implementation
    _ = context
    # Get parameters from event
    output_mode_str = event.get('output_mode', 'full').lower()
    dry_run = event.get('dry_run', True)  # Default to dry run for safety
    names_to_delete = event.get('names_to_delete', TENANT_NAMES_TO_DELETE)
    exception_names = event.get('exception_names', EXCEPTION_TENANT_NAMES)
    exception_ids = event.get('exception_ids', EXCEPTION_TENANT_IDS)
    
    try:
        output_mode = OutputMode(output_mode_str)
    except ValueError:
        return {
            'statusCode': 400,
            'body': json.dumps({
                'error': f'Invalid output_mode: {output_mode_str}. Must be "full" or "compact"'
            })
        }
    
    # Create deleter and run
    deleter = TenantBulkDeleter()
    result = deleter.run(output_mode, dry_run, names_to_delete, exception_names, exception_ids)
    
    if result['success']:
        return {
            'statusCode': 200,
            'body': json.dumps(result)
        }
    else:
        return {
            'statusCode': 500,
            'body': json.dumps(result)
        }


def main():
    """Main function for local execution."""
    import argparse
    
    parser = argparse.ArgumentParser(description='Delete tenants from Frontegg based on name matching')
    parser.add_argument(
        '--mode', 
        choices=['full', 'compact'], 
        default='compact',
        help='Output mode: full (all tenant data) or compact (just name and ID)'
    )
    parser.add_argument(
        '--output', 
        default='deletion_report.log',
        help='Output file path (default: deletion_report.log)'
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        default=True,
        help='Perform a dry run without actually deleting tenants (default: True)'
    )
    parser.add_argument(
        '--execute',
        action='store_true',
        help='Actually execute the deletions (use with caution!)'
    )
    parser.add_argument(
        '--delete-names',
        nargs='+',
        help='List of tenant names to delete (exact match)'
    )
    parser.add_argument(
        '--exclude-names',
        nargs='+',
        help='List of tenant names to never delete'
    )
    parser.add_argument(
        '--exclude-ids',
        nargs='+',
        help='List of tenant IDs to never delete'
    )
    
    args = parser.parse_args()
    
    # Determine if this is a dry run
    dry_run = not args.execute
    
    # Use provided lists or defaults from environment
    names_to_delete = args.delete_names if args.delete_names else TENANT_NAMES_TO_DELETE
    exception_names = args.exclude_names if args.exclude_names else EXCEPTION_TENANT_NAMES
    exception_ids = args.exclude_ids if args.exclude_ids else EXCEPTION_TENANT_IDS
    
    print(f"\n{'=' * 60}")
    print(f"FRONTEGG TENANT BULK DELETION TOOL")
    print(f"{'=' * 60}")
    print(f"Mode: {'DRY RUN' if dry_run else '⚠️  LIVE DELETION ⚠️'}")
    
    if names_to_delete:
        print(f"Tenant names to delete: {', '.join(names_to_delete)}")
    else:
        print(f"⚠️  DELETE ALL MODE: Will delete ALL tenants except protected ones")
    
    if exception_names:
        print(f"Protected tenant names: {', '.join(exception_names)}")
    
    if exception_ids:
        print(f"Protected tenant IDs: {', '.join(exception_ids)}")
    
    print(f"{'=' * 60}\n")
    
    # Create deleter and run
    deleter = TenantBulkDeleter()
    result = deleter.run(OutputMode(args.mode), dry_run, names_to_delete, exception_names, exception_ids)
    
    if result['success']:
        # Write to file
        with open(args.output, 'w') as f:
            f.write(f"Tenant Deletion Report\n")
            f.write(f"{'=' * 50}\n")
            f.write(f"Timestamp: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"Mode: {'DRY RUN' if dry_run else 'LIVE DELETION'}\n")
            
            if names_to_delete:
                f.write(f"Tenant names to delete: {', '.join(names_to_delete)}\n")
            if exception_names:
                f.write(f"Protected tenant names: {', '.join(exception_names)}\n")
            if exception_ids:
                f.write(f"Protected tenant IDs: {', '.join(exception_ids)}\n")
            
            f.write(f"Total tenants scanned: {result['total_tenants']}\n")
            f.write(f"Tenants to delete: {result['tenants_to_delete_count']}\n")
            if not dry_run:
                f.write(f"Tenants deleted: {result['deleted_count']}\n")
                f.write(f"Failed deletions: {len(result['failed_deletions'])}\n")
            f.write(f"Output mode: {result['mode']}\n")
            f.write(f"{'=' * 50}\n\n")
            f.write(json.dumps(result['data'], indent=2))
            
            if result['failed_deletions']:
                f.write(f"\n\nFailed Deletions:\n")
                f.write(json.dumps(result['failed_deletions'], indent=2))
        
        print(f"\n{'=' * 60}")
        print(f"RESULTS:")
        print(f"{'=' * 60}")
        print(f"✅ Total tenants scanned: {result['total_tenants']}")
        print(f"📊 Tenants {'to delete' if dry_run else 'targeted'}: {result['tenants_to_delete_count']}")
        
        if not dry_run:
            print(f"✅ Tenants deleted: {result['deleted_count']}")
            if result['failed_deletions']:
                print(f"❌ Failed deletions: {len(result['failed_deletions'])}")
        
        print(f"📄 Report written to: {args.output}")
        
        # Print summary of tenants to delete/deleted
        if args.mode == 'compact' and result['data']:
            print(f"\n{'Tenants to delete:' if dry_run else 'Processed tenants:'}")
            for tenant in result['data'][:10]:  # Show first 10
                print(f"  - {tenant['name']} (ID: {tenant['tenantId']})")
            if len(result['data']) > 10:
                print(f"  ... and {len(result['data']) - 10} more")
        
        if dry_run and result['tenants_to_delete_count'] > 0:
            print(f"\n💡 To execute the deletion, run with --execute flag")
            print(f"⚠️  Please review the report carefully before executing!")
    else:
        print(f"❌ Error: {result['error']}")
        exit(1)


if __name__ == "__main__":
    main()