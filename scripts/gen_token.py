from app.security import create_token
import sys

user_id = sys.argv[1] if len(sys.argv) > 1 else "user-001"
tenant_id = sys.argv[2] if len(sys.argv) > 2 else "default"
print(create_token(user_id, tenant_id))