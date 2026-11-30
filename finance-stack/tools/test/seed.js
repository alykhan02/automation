// Seeds a throwaway Actual budget with FAKE data for test_actual_admin.sh.
// Runs inside the actual-http-api test container (it ships @actual-app/api):
//   node seed.js   -> prints {"syncId": "..."} on the last line of stdout
const fs = require('fs');
const api = require('@actual-app/api');

const SERVER = process.env.ACTUAL_SERVER_URL || 'http://actual:5006';
const PASSWORD = process.env.ACTUAL_SERVER_PASSWORD;
const DATA_DIR = '/tmp/seed-data';

// [date, raw payee text, amount in cents (negative = outflow), notes]
const VISA = [
  ['2026-09-03', 'Amzn Mktp Caty3x84j23 8662161072', -4599],
  ['2026-09-05', 'Beanfield Technologies Toronto', -6500],
  ['2026-09-08', 'Shoppers Drug Mart 132 Toronto', -2347],
  ['2026-09-15', 'Security National Insurance Co', -14250],
  ['2026-09-20', 'Tim Hortons #2231 Toronto', -425],
  ['2026-09-25', 'Payment Received Thank You', 50000],
  ['2026-09-28', 'Purchase Interest', -1834],
  ['2026-10-02', 'Amazon.ca*Ra7ty6 Amazon.ca', -8999],
  ['2026-10-05', 'Beanfield Technologies Toronto', -6500],
  ['2026-10-10', 'Lego Store Yorkdale Toronto', -12999],
  ['2026-10-15', 'Security National Insurance Co', -14250],
  ['2026-10-18', 'Shoppers Drug Mart 132 Toronto', -1599, 'ALYKHAN VERSI-61008'],
  ['2026-10-22', 'Starbucks 0456 Toronto', -575],
  ['2026-10-25', 'Payment Received Thank You', 60000],
  ['2026-10-28', 'Purchase Interest', -1520],
  ['2026-11-02', 'Amazonca Prime Member Amazon.ca', -999],
  ['2026-11-05', 'Beanfield Technologies Toronto', -6500],
  ['2026-11-12', 'Uber Canada/Ubereats Toronto', -3456],
  ['2026-11-15', 'Security National Insurance Co', -14250],
  ['2026-11-20', 'Mystery Merchant 9981', -1200],
  ['2026-11-25', 'Payment Received Thank You', 40000],
];
const MC = [
  ['2026-09-10', 'Abercrombie & Fitch Eaton Ctr', -8900, 'ALYKHAN VERSI-61008'],
  ['2026-09-14', 'Sp Jd Sports Canada', -11000],
  ['2026-09-21', 'Picktopia Toronto', -2500],
  ['2026-10-04', 'Sp Svp Sports', -7999],
  ['2026-10-12', 'Trisport Events Inc', -9500],
  ['2026-10-19', 'Picktopia Toronto', -2500],
  ['2026-11-03', 'A1parteeputtentry Toronto', -3200],
  ['2026-11-09', 'Loblaws 1012 Toronto', -14532],
  ['2026-11-16', 'Presto Fare/Tor', -1000],
  ['2026-11-23', 'Pickleball Canada Membership', -4500],
];
const AMEX = [
  ['2026-09-12', 'Anthropic Claude.ai Subscription', -2800],
  ['2026-09-19', 'Netflix.com', -1699],
  ['2026-10-07', 'LCBO/RAO #217 Toronto', -4250],
  ['2026-10-12', 'Anthropic Claude.ai Subscription', -2800],
  ['2026-10-19', 'Netflix.com', -1699],
  ['2026-11-01', 'Petro-Canada 12345', -6512],
  ['2026-11-12', 'Anthropic Claude.ai Subscription', -2800],
  ['2026-11-19', 'Netflix.com', -1699],
];
const CHEQUING = [
  ['2026-09-01', 'Payroll Acme Corp', 450000],
  ['2026-10-01', 'Payroll Acme Corp', 450000],
  ['2026-11-01', 'Payroll Acme Corp', 450000],
];
const OFFBUDGET = [['2026-10-15', 'Brokerage Fee Questrade', -995]];

const tx = ([date, payee, amount, notes]) => ({
  date, amount, payee_name: payee, imported_payee: payee, notes: notes || null, cleared: true,
});

(async () => {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  await api.init({ dataDir: DATA_DIR, serverURL: SERVER, password: PASSWORD });
  await api.runImport('Test', async () => {
    const visa = await api.createAccount({ name: 'Visa Infinite', offbudget: false }, 0);
    const mc = await api.createAccount({ name: 'Mastercard', offbudget: false }, 0);
    const amex = await api.createAccount({ name: 'Amex Cobalt', offbudget: false }, 0);
    const chq = await api.createAccount({ name: 'Chequing', offbudget: false }, 0);
    const rrsp = await api.createAccount({ name: 'RRSP Brokerage', offbudget: true }, 0);

    const groups = await api.getCategoryGroups();
    const incomeGroup = groups.find(g => g.is_income);
    let incomeCat = incomeGroup.categories.find(c => /income|salary/i.test(c.name));
    if (!incomeCat) incomeCat = { id: await api.createCategory({ name: 'Salary', group_id: incomeGroup.id }) };

    await api.addTransactions(visa, VISA.map(tx));
    await api.addTransactions(mc, MC.map(tx));
    await api.addTransactions(amex, AMEX.map(tx));
    await api.addTransactions(chq, CHEQUING.map(t => ({ ...tx(t), category: incomeCat.id })));
    await api.addTransactions(rrsp, OFFBUDGET.map(tx));

    // One genuine transfer already in the budget: Chequing -> Amex, $250.
    const payees = await api.getPayees();
    const toAmex = payees.find(p => p.transfer_acct === amex);
    await api.addTransactions(chq, [{ date: '2026-10-26', amount: -25000, payee: toAmex.id, cleared: true }],
      { runTransfers: true });
  });
  const budgets = await api.getBudgets();
  const b = budgets.find(x => x.name === 'Test' && x.groupId);
  await api.shutdown();
  console.log(JSON.stringify({ syncId: b.groupId }));
})().catch(e => { console.error(e); process.exit(1); });
