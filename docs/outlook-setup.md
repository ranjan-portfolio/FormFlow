# Connect FormFlow to an Outlook mailbox

This is for the Microsoft 365 administrator. It gives FormFlow access to **one mailbox only**. FormFlow signs in as an app with its own certificate, so no person's password is used.

You need:

- A Microsoft 365 business plan with Exchange Online, and a mailbox for the forms, such as `forms@contoso.com`
- Permission to register apps in Microsoft Entra
- The Exchange Administrator role, or membership of Organization Management in Exchange

## 1. Create the certificate

On the computer that runs FormFlow, in the project folder:

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=FormFlow" -keyout secrets/graph.pem -out secrets/graph.pem
```

```bash
openssl x509 -in secrets/graph.pem -out secrets/graph.cer
```

`graph.pem` holds the private key. Keep it on this computer and never share it. `graph.cer` is the public part, which you upload in the next step. The certificate lasts one year, so set a reminder to replace it.

## 2. Register the app

In the [Microsoft Entra admin center](https://entra.microsoft.com):

1. Open **App registrations**, choose **New registration**, name it `FormFlow`, and keep **this organization only**.
2. Note the **Application (client) ID** and the **Directory (tenant) ID**.
3. Under **Certificates & secrets**, open **Certificates** and upload `graph.cer`.
4. **Do not add `Mail.Read` or `Mail.Send` under API permissions.** Granted there, they cover every mailbox in the organisation, and the limit in step 3 would have no effect.
5. Open **Enterprise applications**, find `FormFlow`, and note its **Object ID**. It differs from the Object ID under App registrations, which does not work here.

## 3. Allow one mailbox

In PowerShell, with the [Exchange Online module](https://learn.microsoft.com/powershell/exchange/exchange-online-powershell-v2) installed. Replace the IDs and addresses with your own.

```powershell
Connect-ExchangeOnline

# Mark the mailbox. Use an attribute that your organisation does not use for something else.
Set-Mailbox forms@contoso.com -CustomAttribute1 "FormFlow"
New-ManagementScope -Name "FormFlow mailbox" -RecipientRestrictionFilter "CustomAttribute1 -eq 'FormFlow'"

New-ServicePrincipal -AppId <client ID> -ObjectId <Object ID from Enterprise applications> -DisplayName "FormFlow"
New-ManagementRoleAssignment -App <client ID> -Role "Application Mail.Read" -CustomResourceScope "FormFlow mailbox"
New-ManagementRoleAssignment -App <client ID> -Role "Application Mail.Send" -CustomResourceScope "FormFlow mailbox"
```

`Application Mail.Send` is needed only for the test web form and for forwarding low-confidence emails. Leave it out if you use neither.

Anyone who can set that attribute on another mailbox also gives FormFlow access to it.

## 4. Check the limit

```powershell
Test-ServicePrincipalAuthorization -Identity <client ID> -Resource forms@contoso.com
Test-ServicePrincipalAuthorization -Identity <client ID> -Resource someone.else@contoso.com
```

`InScope` should be `True` for the first and `False` for the second. This test does not see permissions granted in Entra, so also check that the app's **API permissions** page lists no mail permissions.

## 5. Switch FormFlow over

In `.env`:

```text
MAILBOX=graph
GRAPH_TENANT_ID=<Directory (tenant) ID>
GRAPH_CLIENT_ID=<Application (client) ID>
GRAPH_CERTIFICATE_FILE=secrets/graph.pem
GRAPH_MAILBOX=forms@contoso.com
GRAPH_ALLOWED_SENDERS=forms@contoso.com, noreply@contoso.com
```

```bash
docker compose up -d && docker compose logs -f worker
```

New permissions can take from 30 minutes to 2 hours to work. Until then the log says that Microsoft Graph refused access, and FormFlow keeps trying.

## If something goes wrong

| Message | What to do |
|---|---|
| Microsoft refused the sign-in (AADSTS...) | Look up the code. Usually the IDs are wrong, or the certificate is missing or has expired. |
| Refused access to the mailbox | Wait up to two hours, then repeat step 4. |
| Mailbox or folder not found | Check `GRAPH_MAILBOX`. `GRAPH_FOLDER` must be a standard name such as `inbox`, or a folder ID. |
| Nothing happens | The sender is not in `GRAPH_ALLOWED_SENDERS`, or the email was more than 7 days old when FormFlow first read the mailbox. |

After changing `.env` or the certificate, run `docker compose up -d --force-recreate worker web-form`.

To remove access at once, disable or delete `FormFlow` under **Enterprise applications**.

Sources: [Exchange access for apps](https://learn.microsoft.com/exchange/permissions-exo/application-rbac), [reading messages](https://learn.microsoft.com/graph/api/user-list-messages), [sending mail](https://learn.microsoft.com/graph/api/user-sendmail)
