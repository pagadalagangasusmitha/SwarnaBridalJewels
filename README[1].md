# Swarna Bridal Jewels — South Indian Bridal Jewelry Store (AWS EC2 + DynamoDB + IAM)

A beginner-friendly, full-stack Flask cloud web application for exploring traditional South Indian bridal jewelry, learning heritage craftsmanship stories, saving wishlists, managing a shopping cart, earning discount coupons through an interactive Bridal Heritage Quiz, and completing atomic discounted checkouts backed by **Amazon DynamoDB** and **AWS IAM** on **Amazon EC2**.

---

## 1. Architecture & AWS Services

- **Amazon EC2 (Amazon Linux 2023):** Hosts the Flask + Gunicorn application server behind a `systemd` service and a Security Group restricted to your IP address for lab testing.
- **AWS IAM (Instance Profile):** Attaches role `SwarnaBridalJewels-EC2-Role` directly to the EC2 instance so Boto3 obtains temporary IMDSv2 credentials automatically with **zero hardcoded AWS keys**.
- **Amazon DynamoDB:** Serverless NoSQL database storing all users, jewelry catalog items, wishlists, shopping carts, quiz coupons, and orders in six tables, using conditional writes and `TransactWriteItems` for atomic checkout and single-use coupon enforcement.

### DynamoDB Tables

| Table Name | Partition Key | Sort Key | Global Secondary Index |
|---|---|---|---|
| `SwarnaJewels_Users` | `email` (`S`) | — | — |
| `SwarnaJewels_Jewelry` | `item_id` (`S`) | — | — |
| `SwarnaJewels_Wishlists` | `user_email` (`S`) | `item_id` (`S`) | — |
| `SwarnaJewels_Carts` | `user_email` (`S`) | `item_id` (`S`) | — |
| `SwarnaJewels_Coupons` | `coupon_code` (`S`) | — | `UserEmailIndex` (`user_email` PK, `created_at` SK) |
| `SwarnaJewels_Orders` | `order_id` (`S`) | — | `UserOrdersIndex` (`user_email` PK, `created_at` SK) |

---

## 2. Repository Structure

```text
SwarnaBridalJewels/
├── templates/
│   ├── admin_dashboard.html
│   ├── base.html
│   ├── cart.html
│   ├── checkout.html
│   ├── error.html
│   ├── index.html
│   ├── item_detail.html
│   ├── login.html
│   ├── orders.html
│   ├── quiz.html
│   ├── register.html
│   └── wishlist.html
├── app.py
├── requirements.txt
├── README.md
├── .gitignore
└── .env.example
```

---

## 3. Prerequisites

1. An AWS account (default region: `us-east-1`).
2. The six DynamoDB tables above created in `us-east-1` (On-Demand capacity mode recommended for student labs).
3. An IAM Role (`SwarnaBridalJewels-EC2-Role`) with trust principal `ec2.amazonaws.com` and the least-privilege policy below attached to your EC2 instance.
4. GitHub account (to upload this repository and clone it onto EC2).

### Least-Privilege IAM Policy (`SwarnaBridalJewels-DynamoDB-Policy`)

Replace `<AWS_REGION>` (e.g. `us-east-1`) and `<AWS_ACCOUNT_ID>` (your 12-digit AWS account ID):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "SwarnaJewelsDynamoDBAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:Scan",
        "dynamodb:DescribeTable",
        "dynamodb:ConditionCheckItem"
      ],
      "Resource": [
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Users",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Jewelry",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Wishlists",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Carts",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Coupons",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Coupons/index/*",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Orders",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/SwarnaJewels_Orders/index/*"
      ]
    }
  ]
}
```

---

## 4. EC2 Setup, Configuration & Deployment (Amazon Linux 2023)

1. **Connect to EC2 via SSH** and install Git + Python 3.12:
   ```bash
   sudo dnf update -y
   sudo dnf install -y git python3.12 python3.12-pip
   ```

2. **Clone your GitHub repository** into `/opt/swarna-bridal-jewels`:
   ```bash
   sudo mkdir -p /opt/swarna-bridal-jewels
   sudo chown ec2-user:ec2-user /opt/swarna-bridal-jewels
   git clone https://github.com/<YOUR_GITHUB_USERNAME>/SwarnaBridalJewels.git /opt/swarna-bridal-jewels
   cd /opt/swarna-bridal-jewels
   ```

3. **Create virtual environment and install packages:**
   ```bash
   python3.12 -m venv venv
   source venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   ```

4. **Create and configure `.env`** (Flask/Gunicorn never load `.env.example` automatically):
   ```bash
   cp .env.example .env
   chmod 600 .env
   python3.12 -c "import secrets; print(secrets.token_hex(32))"
   ```
   Edit `.env` (`nano .env`) and paste the generated 64-character hex key into `FLASK_SECRET_KEY=...`. Confirm `AWS_REGION=us-east-1` and `APP_ENV=production`.

5. **Load environment variables and seed initial data:**
   ```bash
   set -a
   source .env
   set +a
   export FLASK_APP=app.py
   flask seed-data
   flask create-admin
   ```

6. **Create the `systemd` service** (`/etc/systemd/system/swarna-jewels.service`):
   ```ini
   [Unit]
   Description=Swarna Bridal Jewels Gunicorn Application
   After=network.target

   [Service]
   User=ec2-user
   Group=ec2-user
   WorkingDirectory=/opt/swarna-bridal-jewels
   EnvironmentFile=/opt/swarna-bridal-jewels/.env
   ExecStart=/opt/swarna-bridal-jewels/venv/bin/gunicorn --workers 2 --bind 0.0.0.0:5000 app:app
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=multi-user.target
   ```
   Enable and start:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now swarna-jewels
   sudo systemctl status swarna-jewels
   ```

7. **Verify health & website:**
   ```bash
   curl -s http://127.0.0.1:5000/health
   ```
   Then open `http://<EC2_PUBLIC_IP>:5000` from your allowed IP address.

---

## 5. Updating After Code Changes

```bash
cd /opt/swarna-bridal-jewels
git pull origin main
source venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart swarna-jewels
```

---

## 6. Troubleshooting

- **`NoCredentialsError` or `AccessDeniedException`:** Verify IAM role `SwarnaBridalJewels-EC2-Role` is attached to the EC2 instance and that `<AWS_ACCOUNT_ID>` and `<AWS_REGION>` match your DynamoDB tables.
- **`ResourceNotFoundException`:** Confirm all 6 DynamoDB table names and GSIs (`UserEmailIndex`, `UserOrdersIndex`) match `.env` and exist in `AWS_REGION`.
- **Service fails to start (`RuntimeError: FLASK_SECRET_KEY`):** Ensure `.env` exists at `/opt/swarna-bridal-jewels/.env` with `chmod 600` and `FLASK_SECRET_KEY` is not the placeholder value. Check logs via `sudo journalctl -u swarna-jewels -n 50 --no-pager`.
- **Browser connection timeout:** Check your EC2 Security Group allows TCP port `5000` from your current public IP (`My IP`), and access `http://` (not `https://`) in HTTP lab mode.
