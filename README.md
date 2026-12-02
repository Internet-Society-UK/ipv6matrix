# ISOC IPv6 Crawler Instructions
## Crawler
### Installation and Requirements
Use Python 3.11 or newer on Linux. CI is configured to check Python 3.11 and 3.13.

```sh
git clone https://github.com/Internet-Society-UK/ipv6matrix.git
cd ipv6matrix
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp config.props.example config.props
```

The pinned dependencies include the DNS fix; do not edit installed library files.
Traceroute also requires the `mtr-packet` executable from your distribution's mtr package.
Ping and traceroute require raw socket privileges. Run the crawler as a dedicated
Linux service account with `CAP_NET_RAW` granted to that service. Avoid granting
capabilities to the system Python executable, which affects unrelated scripts.
Activate the virtual environment before invoking `./runCrawler`.

Additionally, GeoIP2 databases are needed. To download them you’ll need a free account with Maxmind: https://dev.maxmind.com/geoip/geolite2-free-geolocation-data?lang=en
Then download the mmdb formats of  GeoLite2-City and GeoLite2-ASN  and set the location in config.props:

```
[geoip]
asndb  = ~/crawler/GeoLite2-ASN.mmdb
citydb = ~/crawler/GeoLite2-City.mmdb
```

### Configuration
The configuration is mostly in `config.props`.  There is commentary in there, but you’ll need to set the IP4 and IP6 address under [trace]:
```
[trace]
max_ttl   = 30
timeout   = 2
ip4_local = 46.235.231.117
ip6_local = 2a00:1098:88:b3::2:1
```
This is for traceroute, as the starting IP needs to be set and trying to determine this programmatically proved to be unreliable - sometimes taking the wrong interface - unless an external connection was made, and I didn’t want to rely on connectivity of an external provider.

Please also set the name servers to use in `globals.py`:
`NAMESERVERS = [ "127.0.0.1" ]`
We recommend running a local resolver to save overloading your provider, but any nameservers provided here will be used. The crawler waits while its resolver health check fails; transient record lookup failures stop the feature stage so it can be retried.

The MySQL configuration under `[mysql]` is for where to write summary data for the webserver. Due to how long this takes to import, I recommend using a staging database for this, and importing to the live site later (covered below).

### Running a crawl
To run a crawl, cd into the directory containing the crawler, and run `./runCrawler`.

This shell script will check `./domains/` for files. If empty, it will download the top million sites from Majestic Million and write the domains into `./domains/million.txt` (note this is a naive assumption, it doesn’t check config.props below). If it isn’t empty, the domains are not download.

It’s possible to provide chunks of domains per file in the source directory, but there is no need to do this - the crawler can handle a million domains on a VM with 1GB RAM (more is needed if running your own resolver).

Next it runs the crawler which:
1. Creates or initialises an SQLite database called `ips.db`
2. Iterates through each file in the folder specified in `[dirs].inputdir` (in `config.props`, by default set to `~/ipv6data/crawler/domains`), and run each of the following steps against each file before moving onto the next one. Each file should have a domain per line.
3. It then runs `runFeatures` from `engine.py`, which loads all of the domains from the provided file and files the `job` table with MX and NS records. It additionally guesses NTP and WWW records (using prefixes from config.props)  and inserts these into the `job` table. No A or AAAA records are resolved in this step. Note that each of these can be turned on or off in the `config.props`
4. Next, it runs `processIPs`  from `processIP.py`. This iterates through each unique host from the job table - the idea being that there are a lot of non-unique records here, such as the amount of domains using cloudflare for WWW or Gmail for MX. It will resolve the A and AAAA records for each, and then for each unique IP (again, a lot of these are shared), it runs the metrics (such as traceroute, ping, reverse DNS).
5. Finally it runs `processOutput` from `output.py`. This does two things - writing CSV output into `[dirs].outputdir` (default `~/ipv6data/crawls`, secondly generating MySQL summary data for the webserver (unless disabled). Please note that output can only be generated if `ips.db` still exists.
6. Finally the script moves ips.db into the crawls directory with a timestamp.

By default, the MySQL summary data will be in the `ipv6matrix_staging` database. To bring it live for the webserver, assuming on the same server:
```
BEGIN;
INSERT INTO ipv6matrix.Domains SELECT * FROM ipv6matrix_staging.Domains;
INSERT INTO ipv6matrix.DomainPenetration SELECT * FROM ipv6matrix_staging.DomainPenetration;
INSERT INTO ipv6matrix.HostData SELECT * FROM ipv6matrix_staging.HostData;
INSERT INTO ipv6matrix.Reachability SELECT * FROM ipv6matrix_staging.Reachability;
INSERT INTO ipv6matrix.CrawlExports SELECT * FROM ipv6matrix_staging.CrawlExports;
COMMIT;
```

Once you have verified the data and backed it up, clear staging. `TRUNCATE`
auto-commits in MySQL; it cannot be rolled back by wrapping it in a transaction.
```
TRUNCATE TABLE ipv6matrix_staging.Domains;
TRUNCATE TABLE ipv6matrix_staging.DomainPenetration;
TRUNCATE TABLE ipv6matrix_staging.HostData;
TRUNCATE TABLE ipv6matrix_staging.Reachability;
TRUNCATE TABLE ipv6matrix_staging.CrawlExports;
```
### Resuming a crawl
If `ips.db` exists, the crawler retains its original run ID and resumes each
configured feature independently. A `(domain, feature)` checkpoint is committed
with its DNS jobs after a complete chunk succeeds. Partial results from older
versions are replaced before that feature is checkpointed. NTP does not have to
be enabled for recovery to work. Do not change feature configuration or input
files while resuming a run. Only one crawler should use a given `ips.db`.

MySQL exports commit one TLD at a time, together with a `CrawlExports` checkpoint.
A failed TLD is rolled back and can be retried; completed TLDs are skipped.
CSV files for an incomplete TLD are overwritten on retry, so a partial directory
is not evidence that an export completed. An export error leaves `ips.db` in place.
The archive is created only after all output succeeds.

The existing web API stores daily summaries, so only one independent crawl per
date can be published to a database. Starting another crawl for the same date
will raise a duplicate-key error rather than merge or overwrite previous results.
To start a new crawl, archive or rename `ips.db` first.

### Upgrading an existing MySQL database

Back up both staging and live databases, stop imports, and check these queries
for duplicate keys before applying the migration:

```sql
SELECT date, domain, COUNT(*) FROM Domains GROUP BY date, domain HAVING COUNT(*) > 1;
SELECT date, country, tld, COUNT(*) FROM DomainPenetration GROUP BY date, country, tld HAVING COUNT(*) > 1;
SELECT date, country, tld, service, COUNT(*) FROM Reachability GROUP BY date, country, tld, service HAVING COUNT(*) > 1;
```

Resolve any duplicates using your archived crawl data. The migration does not
delete or select between conflicting historical measurements. Apply
`webserver/migrations/001_transactional_exports.sql` once to each database.
MySQL DDL auto-commits; if interrupted, inspect which statements completed before
continuing. Use `webserver/ipv6matrix.sql` only to initialise a new database;
its `DROP TABLE` statements are unsuitable for upgrading existing data.

Legacy partial exports have no reliable completion marker. Rebuild them from the
archived SQLite data into a clean staging database rather than inferring success
from the presence of `HostData` rows. The exporter refuses non-InnoDB tables.
These changes correct future exports; they do not modify existing published data.

### SQLite Schema
The schema is as follows:
```
CREATE TABLE soa  (host, primaryBySOA, primaryByRank, primaryInHouse, secondary, total, soa);
CREATE TABLE ip4  (host, ip, asn, city, region_name, country_code, longitude, latitude);
CREATE TABLE ip6  (host, ip, valid, id, type);
CREATE TABLE job  (type, domain, host, priority, UNIQUE(type, domain, host));
CREATE TABLE ping (ip TEXT PRIMARY KEY, count INTEGER, min REAL, avg REAL, max REAL, mdev REAL);
CREATE TABLE feature_state (domain TEXT, feature TEXT, PRIMARY KEY(domain, feature));
CREATE TABLE crawl_run (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), run_id TEXT NOT NULL);
CREATE TABLE rdns (ip PRIMARY KEY, reverse);
CREATE TABLE tcp  (ip PRIMARY KEY, port25, port80, port443, starttls);
CREATE TABLE tracert (ip PRIMARY KEY, mtu, hops, path);
```

Essentially there is a table, `job`, to hold all of the records minus A/AAAA records, so all MX, WWW, NTP and MX records will be listed here.
The exception being `SOA`, which has its own table.
Then there are `ip4` and `ip6` tables which map hostnames to IP addresses (the purpose being so that each IP is only analysed once)
Finally, there are a number of tables for IP analysis - `ping`, `dns`, `tcp` (for connectivity to various ports), and `tracert`.

## Maintenance
* The GeoIP databases should be updated periodically
* The crawls directory should be backed up (I’d recommend taking the full home directory)
* If the disk starts filling up, crawls/ip*db can be deleted. This will prevent the output script being run again, but it is possible to recreate the ip.db from the CSV files if necessary (the functionality would need implementing)
* MySQL on the webserver should be backed up after every crawl, but daily is safer.
* Everything else can be restored from git.

## Webserver
The webserver is in the `webserver/` directory of this repository.

### Apache Configuration
First enable proxying:
`a2enmod proxy`
`a2enmod proxy_http`

Overwrite the default vhost (feel free to customise this):
```
<VirtualHost *:80>
	ProxyRequests Off
	ProxyPass / http://localhost:3000/
	ProxyPassReverse / http://localhost:3000/
</VirtualHost>
```

Restart apache2. Probably either `systemctl restart httpd` or `systemctl restart apache2`

### Node configuration
Install Node.js 22 or 24 and npm 10 or newer using your platform's supported
installation method. In `webserver/`, run `npm ci` to install the locked packages.
Use `npm run dev` for native watch mode or `npm start` for production.

Install pm2:
`npm install pm2 -g`

Create a directory for node to run from:
`mkdir -p /var/www/node`

Create a user to run node as:
`useradd -d /var/www/node node`

Clone the complete repository, then give the service user ownership:
```sh
git clone https://github.com/Internet-Society-UK/ipv6matrix.git /var/www/node/ipv6matrix
chown -R node:node /var/www/node/ipv6matrix
```

Next install MySQL. Instructions for this are outside scope, but wherever you choose to install it, create the required tables with `ipv6matrix.sql`, configure a user, and add the connection details into `config/dbConfig.json` in the form:
```
{
    "host"       : "localhost",
    "user"       : "matrixuser",
    "database"   : "matrix",
    "password"   : "supersecurepassword"
}
```


`su node --shell=/bin/bash`
`cd /var/www/node/ipv6matrix/webserver`
`npm ci`
`NODE_ENV=production pm2 start server.js --name ipv6matrix`
`pm2 save`

You should now see the server running:
`pm2 list`

It can be stopped and started with `pm2 start ipv6matrix` and `pm2 stop ipv6matrix` respectively.

To ensure it comes up after a reboot, run as root:
`/usr/local/bin pm2 startup -u node`

You’ll need to manually edit the systemd as the above command expects sudo to set the paths correctly, which it didn’t have.

Edit `/etc/systemd/system/pm2-node.service`
Change the following two lines to have the correct path:
```
Environment=PM2_HOME=/var/www/node/.pm2
PIDFile=/var/www/node/.pm2/pm2.pid
```

Then: `systemctl daemon-reload`.

The app should now automatically restart, and come back after reboot, without needing root.


## Verification

With the Python virtual environment active:

```sh
python -m unittest discover -s tests -v
cd webserver
npm ci --ignore-scripts
npm test
```

The offline tests do not probe external hosts or require raw socket privileges.
The optional MySQL integration tests create and drop disposable databases named
`ipv6matrix_test_<random>`. Enable them with `MYSQL_TEST_HOST`,
`MYSQL_TEST_USER`, `MYSQL_TEST_PASSWORD`, and optionally `MYSQL_TEST_PORT`, using
an isolated test server and an account that can create databases. CI is configured to run these
against MySQL 8.0, including migration, rollback, and resume checks.

Run the webserver under an unprivileged account from startup. It does not switch
accounts after binding its socket, and refuses to start as root.
