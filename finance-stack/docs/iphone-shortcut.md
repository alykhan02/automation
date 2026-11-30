# iPhone Shortcut: log Apple Pay taps into Actual Budget

Every time you tap one of your 3 credit cards with Apple Pay, your iPhone sends the purchase
to your Actual Budget server on the Mac mini, through Tailscale. The weekly QFX import still
runs. It clears these entries and fills in anything the phone missed.

**Requirements**

- iOS 17 or later. The Wallet "Transaction" automation and the "Run Immediately" option need it.
- The Tailscale app on the iPhone, signed in to the same tailnet as the Mac mini.
- The Shortcuts app. It comes with iOS.

**Design: two parts**

| Part | What it is | Why |
|---|---|---|
| 1. **Log Purchase** | A normal shortcut that does all the work. It takes `{amount, merchant, account}`, or asks you for them when run by hand. | You can test it from the Shortcuts app without tapping a card. All the settings are in one place. |
| 2. **Three automations** | One Wallet automation per card. Each one passes the tap's amount and merchant, plus that card's name, to Log Purchase. | A Wallet automation is set up per card, and each card has its own Actual account. |

---

## 0. Collect the values you need (on the Mac mini)

| Value | Where to get it |
|---|---|
| `BUDGET_SYNC_ID` | `4b9046b1-7fbc-4624-bf17-87b7a524a6b4` (budget "My Finances") |
| `ACCOUNT_ID` × 3 | In your repo checkout: `cd finance-stack/trial && ./start-on-tailnet.sh --list-accounts`. Or open the account in Actual and copy the id from the URL `…/accounts/<id>`. |
| `PHONE_TOKEN` | `grep PHONE_TOKEN finance-stack/trial/.env.tailnet` |

Choose a short **card key** for each card, for example `Amex`, `Visa`, `Mastercard`. The key
only needs to match exactly (it is case-sensitive) between the Config dictionary and the
automations. It does not need to match the card's name in Wallet.

Getting the token onto the phone: AirDrop it to yourself, or use Universal Clipboard. Delete any
copy you made along the way. Do not send it in a chat or email.

Endpoint (one per card):

```
POST https://alykhans-mac-mini-2.tail93ecc1.ts.net:8445/v1/budgets/<BUDGET_SYNC_ID>/accounts/<ACCOUNT_ID>/transactions/import
X-Phone-Token: <PHONE_TOKEN>
Content-Type: application/json
```

---

## 1. Turn on Tailscale VPN On Demand (iPhone)

The phone has to be on the tailnet when you tap. If it is not, the request fails. Nothing is
lost: the QFX import picks up the purchase.

1. Open the **Tailscale** app and sign in to your tailnet.
2. Turn on **VPN On Demand** in Tailscale's settings. Where this setting sits differs between
   app versions. You can also find it at iOS **Settings → VPN → (i) next to Tailscale →
   Connect On Demand**.
3. Check it: in Safari, open `https://alykhans-mac-mini-2.tail93ecc1.ts.net:8445/`. Any
   response, even an error page, shows the server can be reached. A "server not found" or
   timeout means it cannot.

---

## 2. Build the "Log Purchase" shortcut

Open **Shortcuts** → **Shortcuts** tab → **+** (top right). Tap the name at the top, choose
**Rename**, and type `Log Purchase`.

**Input setting.** Some iOS versions show a row at the top of the editor such as "Receive
**Any** input from **Nowhere**". Others put it under the **(i)** / Details button. Set it to
accept **Dictionaries** (or **Any**). If you see **"If there's no input"**, choose
**Continue**. Step 2.3 below handles the case with no input.

To add an action, use the search bar at the bottom ("Search for apps and actions"). To insert a
variable into a field, tap the field and pick the variable from the bar above the keyboard, or
long-press the field and choose **Select Variable**.

### 2.1 Config: the only place you edit values

| # | Action | Set it to |
|---|---|---|
| 1 | **Dictionary** | Add these items (tap **Add new item** and pick the type):<br>• **Text** `token` = your PHONE_TOKEN<br>• **Text** `budget` = `4b9046b1-7fbc-4624-bf17-87b7a524a6b4`<br>• **Dictionary** `cards`, with three **Text** items inside it:<br>  `Amex` = `<ACCOUNT_ID for Amex>`<br>  `Visa` = `<ACCOUNT_ID for Visa>`<br>  `Mastercard` = `<ACCOUNT_ID for Mastercard>` |
| 2 | **Set Variable** | Variable name `Config`, Input = **Dictionary** |
| 3 | **Get Dictionary Value** | Get **Value** for `token` in `Config` |
| 4 | **Set Variable** | `Token` = Dictionary Value |
| 5 | **Get Dictionary Value** | Get **Value** for `budget` in `Config` |
| 6 | **Set Variable** | `Budget` = Dictionary Value |
| 7 | **Get Dictionary Value** | Get **Value** for `cards` in `Config` |
| 8 | **Set Variable** | `Cards` = Dictionary Value |

### 2.2 Read the input, or ask for it

| # | Action | Set it to |
|---|---|---|
| 9 | **If** | Input = **Shortcut Input**, condition **has any value** |
| 10 | **Get Dictionary Value** (inside If) | Value for `amount` in **Shortcut Input** |
| 11 | **Set Variable** | `RawAmount` = Dictionary Value |
| 12 | **Get Dictionary Value** | Value for `merchant` in **Shortcut Input** |
| 13 | **Set Variable** | `Merchant` = Dictionary Value |
| 14 | **Get Dictionary Value** | Value for `account` in **Shortcut Input** |
| 15 | **Set Variable** | `CardKey` = Dictionary Value |
| 16 | **Otherwise** | (comes with the If action) |
| 17 | **Ask for Input** | Type **Number**, Prompt `Amount (e.g. 12.34)` |
| 18 | **Set Variable** | `RawAmount` = Provided Input |
| 19 | **Ask for Input** | Type **Text**, Prompt `Merchant` |
| 20 | **Set Variable** | `Merchant` = Provided Input |
| 21 | **Get Dictionary Value** | Get **All Keys** in `Cards` |
| 22 | **Choose from List** | List = Keys, Prompt `Which card?` |
| 23 | **Set Variable** | `CardKey` = Chosen Item |
| 24 | **End If** | (comes with the If action) |

> If you would rather have fixed menu buttons, use **Choose from Menu** with one option per
> card key, and put a **Text** `Amex` (and so on) plus **Set Variable** `CardKey` under each
> option. Choose from List reads its options from `Cards`, so you never have to update it.

### 2.3 Look up the account and check it exists

| # | Action | Set it to |
|---|---|---|
| 25 | **Get Dictionary Value** | Value for **CardKey** (insert the variable as the key) in `Cards` |
| 26 | **Set Variable** | `AccountID` = Dictionary Value |
| 27 | **If** | `AccountID` **does not have any value** |
| 28 | **Show Notification** | `Log Purchase: unknown card "CardKey". Check the Config dictionary.` |
| 29 | **Stop This Shortcut** | |
| 30 | **End If** | (delete the empty **Otherwise** if it was added) |

### 2.4 Amount → negative integer cents

The Wallet **Amount** is a currency value, for example `$12.34`. These steps turn it into
`-1234`.

| # | Action | Set it to |
|---|---|---|
| 31 | **Get Numbers from Input** | Input = `RawAmount` (pulls `12.34` out of `$12.34`) |
| 32 | **Calculate** | `Numbers` **×** `-100` |
| 33 | **Round Number** | Round **Calculation Result** to **Ones Place**, mode **Normal**. This fixes floating-point results such as `-1233.9999`. |
| 34 | **Set Variable** | `Cents` = Rounded Number |

Sign: this always makes the amount **negative**, which records a purchase. Refunds and other
positive amounts are not handled here. Let the QFX import bring those in. If you later want them
handled, add an If on the transaction type before step 32 and multiply by `100` instead.

### 2.5 Date and unique id

| # | Action | Set it to |
|---|---|---|
| 35 | **Format Date** | Date = **Current Date**, Date Format **Custom**, Format String `yyyy-MM-dd` |
| 36 | **Set Variable** | `TxnDate` = Formatted Date |
| 37 | **Format Date** | Date = **Current Date**, Date Format **Custom**, Format String `yyyyMMddHHmmssSSS` |
| 38 | **Text** | `applepay-` followed by the **Formatted Date** variable (no space) |
| 39 | **Set Variable** | `ImportedID` = Text |

`imported_id` is different for every tap. If the same id is sent again, the server does not
create a second entry.

### 2.6 Build the URL and send

| # | Action | Set it to |
|---|---|---|
| 40 | **Text** | `https://alykhans-mac-mini-2.tail93ecc1.ts.net:8445/v1/budgets/` **Budget** `/accounts/` **AccountID** `/transactions/import` (one line, no spaces) |
| 41 | **Get Contents of URL** | URL = **Text**. Tap **Show More** and set:<br>• **Method**: `POST`<br>• **Headers**: `X-Phone-Token` = **Token**, `Content-Type` = `application/json`<br>• **Request Body**: **JSON**, with these fields:<br>  • **Boolean** `defaultCleared` = **False**<br>  • **Array** `transactions`. Inside it, **Add new item** → **Dictionary** with:<br>    **Text** `date` = **TxnDate**<br>    **Number** `amount` = **Cents**<br>    **Text** `payee_name` = **Merchant**<br>    **Text** `notes` = `Apple Pay`<br>    **Text** `imported_id` = **ImportedID**<br>  • **For the first tests only**: **Boolean** `dryRun` = **True** (see section 4) |

Fallback, if your iOS version will not let you nest a Dictionary inside the Array: put the body
in a **Text** action instead,

```
{"defaultCleared":false,"transactions":[{"date":"TxnDate","amount":Cents,"payee_name":"Merchant","notes":"Apple Pay","imported_id":"ImportedID"}]}
```

with the four names replaced by their variables. Then set Request Body to **File** and choose
that Text. Keep the `Content-Type` header. A merchant name that contains `"` would break this
form, so use the JSON form when you can.

### 2.7 Check the response and notify on failure

A successful response looks like `{"data":{"errors":[],"added":["<id>"],"updated":[]}}`.

| # | Action | Set it to |
|---|---|---|
| 42 | **Get Dictionary Value** | Value for `data` in **Contents of URL** |
| 43 | **Get Dictionary Value** | Value for `added` in **Dictionary Value** (the one from step 42) |
| 44 | **Count** | Count **Items** in Dictionary Value |
| 45 | **If** | **Count** **is greater than** `0` |
| 46 | *(leave empty)*, or **Show Notification** `Logged Merchant RawAmount` if you want a confirmation every time | |
| 47 | **Otherwise** | |
| 48 | **Show Notification** | `Actual: NOT added: Merchant RawAmount (CardKey). Response: Contents of URL` |
| 49 | **End If** | |

The notification at step 48 covers 403s, empty responses, duplicates (`added: []`, with the
transaction under `updatedPreview`) and dry runs. The response text in the notification shows
which one it was.

Note: if the server cannot be reached at all (Tailscale off, timeout), **Get Contents of URL**
raises an error and the shortcut stops before step 42. iOS then shows its own error. Shortcuts
has no try/catch.

---

## 3. Create the three automations (one per card)

Do this once for each card.

1. **Shortcuts** → **Automation** tab → **+** (top right). On a fresh install, tap
   **New Automation** or **Create Personal Automation** instead.
2. Scroll to **Wallet** and tap it. Some iOS versions label it **Transaction**.
3. **When I tap**: tap **Choose** and select **only one** card. Leave any merchant or category
   filters at their defaults (any). Which filters appear depends on the iOS version.
4. Choose **Run Immediately**. **Notify When Run** is up to you: on shows a banner on every
   tap, off is silent. Tap **Next**.
5. Tap **New Blank Automation**.
6. Add a **Dictionary** action with three **Text** items:
   - `amount` = **Shortcut Input**. Tap the inserted token and pick **Amount** from its
     property list.
   - `merchant` = **Shortcut Input** → **Merchant**.
   - `account` = the card key for **this** card, typed exactly as in Config (for example `Amex`).
7. Add **Run Shortcut**: choose **Log Purchase**, set its input to **Dictionary**. Tap the
   arrow or **Show More** and turn **Show When Run** off.
8. Tap **Done**.

Repeat for the other two cards, changing only the card selected in step 3 and the `account` key
in step 6.

**Why one automation per card?** The automation knows which card was tapped only from the
trigger you chose. Each card is its own account in Actual with its own `ACCOUNT_ID`, so each
trigger passes its own fixed key. Putting all 3 cards in one trigger would send every purchase
to the same account.

---

## 4. Test plan

Run these steps in order. Do not skip ahead.

| Step | How | What to expect |
|---|---|---|
| 1. Allow network access | Tailscale on. Run **Log Purchase** by hand from the Shortcuts tab. The first time, iOS asks whether Log Purchase may connect to `alykhans-mac-mini-2.tail93ecc1.ts.net`. Choose **Always Allow**. | If you never answer this prompt, automations can fail without any message. |
| 2. Dry run | Keep `dryRun` = True in step 41. Run by hand: amount `12.34`, merchant `Test`, pick a card. Temporarily add **Quick Look** (or **Show Result**) with **Contents of URL** after step 41. | A 200 response that says what would be added. The step 48 notification appears, which is fine for a dry run. Actual shows nothing new. |
| 3. Check each card | Repeat step 2 for each of the 3 cards. | All three return 200, not 403. A 403 means a wrong token or ACCOUNT_ID (see section 5). |
| 4. Real $0.01 entry | **Delete the `dryRun` field.** Run by hand: amount `0.01`, merchant `Shortcut test`. | No failure notification. In Actual, the right account has an uncleared `-0.01` "Shortcut test" entry dated today. Delete it afterwards. |
| 5. Duplicate check (optional) | Hard to do by hand, because each run makes a new id. You can skip it. | Re-sending the same id returns `added: []`. |
| 6. Real tap | Remove the Quick Look action. Buy something small with Apple Pay on each card. | Within a few seconds an uncleared entry appears in that card's account, with the merchant name and a negative amount. |
| 7. Reconcile | After the next weekly QFX import. | The tap entry is matched and **cleared**, not duplicated. |

---

## 5. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Notification shows a 403 or an empty response | Wrong `token`, wrong `ACCOUNT_ID`, a typo in the URL, or an account that is not on the phone token's allowed list. The proxy deliberately gives no detail. | Copy `PHONE_TOKEN` again from `.env.tailnet`. Run `--list-accounts` again and compare the ids. Check step 40 has no spaces or line breaks. |
| 413 | Body too large | You should only see this if the merchant or notes text is very long, or the body was built wrong. Check step 41. |
| iOS error such as "could not connect" / "timed out" / "server not found" | Tailscale off, or the Mac mini or the server is down | Turn on VPN On Demand (section 1). Check the server on the Mac mini. Missed taps come in with the QFX import. |
| Amount is positive in Actual | The `-100` in step 32 is `100` | Set the Calculate action to `× -100`. |
| Amount is 100× too big or too small | The Number field received text, or the Round step was skipped | Make sure `amount` is a **Number** field holding `Cents`, and that step 33 rounds to Ones Place. |
| Wrong amount over $999 | Thousands separator in the Wallet amount (`$1,234.56`) | Check one large purchase. If it parses wrongly, add **Replace Text** `,` → (nothing) on `RawAmount` before step 31. |
| "unknown card" notification | The automation's `account` key does not exactly match a key in `cards` | Make the spelling and capitalisation the same in both places. |
| Duplicates in Actual | The QFX import ran before the tap entry existed, or the date or amount differ (for example a tip added later) | Merge or delete in Actual. Each tap's `imported_id` is unique, so the shortcut itself does not create duplicates. |
| Nothing happens on tap | Automation not set to **Run Immediately**, wrong card selected, automation turned off, or the network prompt was never answered | Open the automation and check the card and **Run Immediately**. Run Log Purchase by hand once and choose **Always Allow** (test step 1). |
| Online, physical-card or subscription purchase missing | Expected. The Wallet trigger only fires for in-person Apple Pay taps, and iOS cannot read bank-app notifications. | These come in with the weekly QFX import. |
| Entry shows as uncleared | Expected (`defaultCleared: false`) | The QFX import clears it. |

---

## 6. Privacy and security

- **The token is stored in the shortcut.** Shortcuts sync through iCloud. Turn on **Advanced
  Data Protection** (iOS **Settings → [your name] → iCloud → Advanced Data Protection**) so the
  synced shortcut is end-to-end encrypted.
- **Do not share the shortcut.** An iCloud share link or exported file includes the Config
  dictionary, token included. Remove the token before sharing it with anyone.
- **What a leaked token can do.** It can only **add** transactions to the listed card
  accounts. It cannot read, change or delete anything. The server is also reachable only from
  inside your tailnet.
- **Rotating the token:**
  1. On the Mac mini, change `PHONE_TOKEN` in `finance-stack/trial/.env.tailnet`.
  2. Run the start script again (`./start-on-tailnet.sh` in `finance-stack/trial`).
  3. On the iPhone, update `token` in the Config dictionary of **Log Purchase**. You do not need
     to change the automations.
  4. Run test steps 2 to 4 again.
