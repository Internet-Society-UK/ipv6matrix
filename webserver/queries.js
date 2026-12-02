'use strict';

// SQL identifiers and expressions come only from this fixed schema. Every
// request value is passed separately to mysql's parameter binding.
const sum = (column, alias = column) => `SUM(\`${column}\`) AS \`${alias}\``;
const sums = (...columns) => columns.map(column => sum(column));
const hostGroups = ['tld', 'country', 'type'];
const summaries = {
  hosts: { table: 'HostData', groups: hostGroups, sample: 'hosts', columns: [sum('hosts'), 'SUM(hosts6) + SUM(dualstack) AS hosts6'] },
  domains: { table: 'DomainPenetration', groups: ['tld', 'country'], sample: 'domains', columns: sums('domains', 'domains6', 'www', 'ns', 'mx', 'ntp') },
  reach: { table: 'Reachability', groups: ['tld', 'country', 'service'], sample: 'hosts4', columns: sums('hosts4', 'hosts6', 'reach4', 'reach6') },
  dualstack: { table: 'HostData', groups: hostGroups, sample: 'hosts', columns: sums('hosts', 'hosts4', 'hosts6', 'dualstack', 'noip') },
  ping: { table: 'HostData', groups: hostGroups, sample: 'hosts', columns: [sum('pinghosts', 'hosts'), ...sums('faster', 'ping4', 'ping6', 'hosts4', 'hosts6', 'dualstack')] },
  path: { table: 'HostData', groups: hostGroups, sample: 'hosts', columns: [sum('pathhosts', 'hosts'), ...sums('fewer', 'hops4', 'hops6'), 'SUM(hops6) / NULLIF(SUM(hops4), 0) AS hopratio'] },
  country: { table: 'HostData', groups: hostGroups, sample: 'hosts', columns: [
    ...sums('hosts', 'hosts4'), 'SUM(hosts6) + SUM(dualstack) AS hosts6', sum('hosts6', 'hosts6only'),
    ...sums('dualstack', 'noip', 'pinghosts', 'faster', 'ping4', 'ping6', 'pathhosts', 'fewer', 'hops4', 'hops6'),
  ] },
};

function invalid(message) {
  const error = new Error(message);
  error.status = 400;
  throw error;
}

function listFilter(value, column, conditions, values) {
  if (value === undefined) return;
  if (typeof value !== 'string') invalid(`Invalid ${column} filter`);
  const list = value.split(',');
  if (list.length > 100 || list.some(item => !item.length)) invalid(`Invalid ${column} filter`);
  conditions.push(`\`${column}\` IN (${list.map(() => '?').join(', ')})`);
  values.push(...list);
}

function buildSummary(name, params = {}, filters = {}) {
  if (!Object.hasOwn(summaries, name)) invalid('Invalid summary');
  const spec = summaries[name];
  const columns = ['`date`', ...spec.columns];
  const groups = ['`date`'];
  const conditions = [];
  const values = [];
  if (params.group !== undefined) {
    if (!spec.groups.includes(params.group)) invalid('Invalid grouping for this summary');
    columns.push(`\`${params.group}\``);
    groups.push(`\`${params.group}\``);
  }
  if (params.country !== undefined) {
    if (typeof params.country !== 'string') invalid('Invalid country filter');
    conditions.push('`country` = ?');
    values.push(params.country);
  }
  if (filters.types !== undefined && spec.table !== 'HostData') invalid('Types are not supported for this summary');
  listFilter(filters.types, 'type', conditions, values);
  listFilter(filters.tlds, 'tld', conditions, values);
  let text = `SELECT ${columns.join(', ')} FROM \`${spec.table}\``;
  if (conditions.length) text += ` WHERE ${conditions.join(' AND ')}`;
  text += ` GROUP BY ${groups.join(', ')}`;
  if (filters['min-sample'] !== undefined) {
    const sample = filters['min-sample'];
    if (typeof sample !== 'string' || !/^\d+$/.test(sample) || !Number.isSafeInteger(Number(sample))) {
      invalid('min-sample must be a non-negative integer');
    }
    text += ` HAVING \`${spec.sample}\` >= ?`;
    values.push(Number(sample));
  }
  text += ` ORDER BY ${groups.join(', ')}`;
  return { text, values };
}

module.exports = { buildSummary };
