import csv
import os
import mysql.connector
import globals

def processOutput(conn, outputDir, currentRun, onFeatures, config, tlds, onMetrics, screen):
    """Export complete TLDs; commit the data and checkpoint together."""
    c = conn.cursor()
    mysqldb = None
    mysqlc = None
    date = currentRun.split("_")[0]
    pending = set(tlds)
    try:
        if config.getboolean("mysql", "enabled"):
            mysqldb = mysql.connector.connect(
                host=config.get("mysql", "mysql_host"),
                user=config.get("mysql", "mysql_user"),
                password=config.get("mysql", "mysql_pass"),
                database=config.get("mysql", "mysql_db"),
            )
            mysqldb.autocommit = False
            mysqlc = mysqldb.cursor()
            validateExportSchema(mysqlc)
            mysqlc.execute("SELECT tld FROM CrawlExports WHERE crawl_id = %s", (currentRun,))
            pending.difference_update(row[0] for row in mysqlc)
        for tld in sorted(pending):
            exportTld(c, mysqlc, date, tld, outputDir, currentRun, onFeatures, onMetrics, screen)
            if mysqldb is not None:
                mysqlc.execute(
                    "INSERT INTO CrawlExports (crawl_id, tld, date) VALUES (%s, %s, %s)",
                    (currentRun, tld, date),
                )
                mysqldb.commit()
    except BaseException:
        if mysqldb is not None:
            mysqldb.rollback()
        raise
    finally:
        # A failed export can be retried using the same SQLite connection.
        for table in ("tempreach", "tmp_ping", "tmp_path"):
            c.execute(f"DROP TABLE IF EXISTS temp.{table}")
        c.close()
        if mysqlc is not None:
            mysqlc.close()
        if mysqldb is not None:
            mysqldb.close()


def validateExportSchema(mysqlc):
    tables = {"domains", "domainpenetration", "hostdata", "reachability", "crawlexports"}
    mysqlc.execute("SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()")
    engines = {name.lower(): engine for name, engine in mysqlc}
    if any((engines.get(table) or "").lower() != "innodb" for table in tables):
        raise RuntimeError("Export requires InnoDB tables and CrawlExports; apply webserver/migrations/001_transactional_exports.sql first")


def exportTld(c, mysqlc, date, tld, outputDir, currentRun, onFeatures, onMetrics, screen):
    metricDir = f"{outputDir}/{tld}/{currentRun}"
    os.makedirs(metricDir, exist_ok=True)
    if mysqlc is not None:
        generateReachability(c, mysqlc, date, tld, screen)
        generateDomains(c, mysqlc, date, tld, screen)
    for f in onFeatures:
        outputFile='%s/%s/%s/%s_%s.log' %(outputDir, tld, currentRun, f, tld) # crawls/com/2021-01-01__17-00-00/MX_com.log
        if f == 'MX' or f == 'NS':
            # We need priority for these, and don't need to check if they resolve because they came from DNS queries (so even if n/a n/a they are valid, as long as host != n/a)
            c.execute(f"select '{f}',  domain, job.host, ip4.ip, ip6.ip, priority from job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.type='{f}' AND job.host != 'n/a' AND job.tld = ?;", (tld, ))
        elif f == 'WWW' or f == 'NTP':
            c.execute(f"select '{f}', domain, job.host, ip4.ip, ip6.ip from job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.type='{f}' AND job.tld = ? AND (ip4.ip || ip6.ip != 'n/an/a');", (tld, ))
        else:
            screen.info(f"Feature {f} is unimplemented")
            break
        output = c.fetchall()
        writeCSV(outputFile, output)
        metricDir = '%s/%s/%s' %(outputDir, tld, currentRun)
        generateHostData(c, mysqlc, date, tld, f, screen)
        if 'reverse' in onMetrics:
            processReverse(c, tld, f, metricDir)
        if 'geoip' in onMetrics:
            # Ideally the generateHostData would be done here, but if geoip is off we need the data anyway (with ZZ)
            processGeoIP  (c, tld, f, metricDir)
        if 'ip6Type' in onMetrics:
            processIp6Type(c, tld, f, metricDir)
        if (f == 'MX'):
            if 'tcp25' in onMetrics:
                processTCP(c, tld, f, metricDir, "25")
                processTLS(c, tld, f, metricDir)
        if (f == 'WWW'):
            if 'tcp80' in onMetrics:
                processTCP(c, tld, f, metricDir, "80")
            if 'tcp443' in onMetrics:
                processTCP(c, tld, f, metricDir, "443")
    if 'ping' in onMetrics:
        processPing   (c, tld, onFeatures, metricDir, mysqlc, date, screen)
    if 'path' in onMetrics:
        processPath   (c, tld, onFeatures, metricDir, mysqlc, date, screen)
    if "soa" in onMetrics:
        processSOAOutput(c, tld, outputDir, currentRun)

def generateReachability(c, mysqlc, date, tld, screen):
    c.execute("CREATE TEMPORARY TABLE tempreach (domain, host, country, type, ip4, ip6, tcp80_4, tcp80_6, tcp443_4, tcp443_6, tcp25_4, tcp25_6, UNIQUE(type, domain, host));")
    c.execute("CREATE INDEX IF NOT EXISTS type ON tempreach(type);")
    c.execute("INSERT INTO tempreach (domain, host, country, type, ip4, ip6) SELECT domain, job.host, country_code, job.type, ip4.ip, ip6.ip FROM job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.tld = ?;", (tld, ))
    c.execute("UPDATE tempreach SET country  = 'ZZ' WHERE country = 'n/a'");
    reachTypes = [("25", "MX", "SMTPS"), ("80", "WWW", "HTTP"), ("443", "WWW", "HTTPS")]
    for reachType in reachTypes:
        c.execute(f"UPDATE tempreach SET tcp{reachType[0]}_4  = True WHERE ip4 IN (SELECT ip FROM tcp WHERE port{reachType[0]}  = 'True' AND ip != 'n/a');")
        c.execute(f"UPDATE tempreach SET tcp{reachType[0]}_6  = True WHERE ip6 IN (SELECT ip FROM tcp WHERE port{reachType[0]}  = 'True' AND ip != 'n/a');")
        c.execute(f"SELECT ifnull(country, 'ZZ') as country, COUNT(IIF(ip4='n/a', NULL, ip4)) as hosts4, COUNT(IIF(ip6='n/a', NULL, ip6)) as hosts6, TOTAL(tcp{reachType[0]}_4) as reach4, TOTAL(tcp{reachType[0]}_6) as reach6 FROM tempreach WHERE type = '{reachType[1]}' GROUP BY country")
        for row in c:
            try:
                mysqlc.execute("INSERT INTO Reachability (date, tld, service, country, hosts4, hosts6, reach4, reach6) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", (date,tld,reachType[2])+row)
                mysqlc.execute("DELETE FROM Reachability WHERE country = 'ZZ';") # 2022-02-16 - ZZ should be excluded from stats

            except Exception as e:
                screen.info(e)
                raise
    c.execute("DROP TABLE tempreach")

def generateDomains(c, mysqlc, date, tld, screen):
    query = """
    SELECT d.domain,
    (SELECT country_code FROM job JOIN ip4 ON job.host = ip4.host WHERE job.domain = d.domain LIMIT 1) as country,
    (SELECT COUNT(*) FROM job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.type = 'WWW' AND job.domain=d.domain AND (ip4.ip || ip6.ip != 'n/an/a')) as www_hosts,
    (SELECT COUNT(*) FROM job JOIN ip6 ON job.host = ip6.host WHERE job.type = 'WWW' AND job.domain=d.domain AND (ip6.ip != 'n/a')) as www_hosts6,
    (SELECT COUNT(*) FROM job WHERE job.type = 'NS' AND job.domain=d.domain) as ns_hosts,
    (SELECT COUNT(*) FROM job JOIN ip6 ON job.host = ip6.host WHERE job.type = 'NS' AND job.domain=d.domain AND (ip6.ip != 'n/a')) as ns_hosts6,
    (SELECT COUNT(*) FROM job WHERE job.type = 'MX' AND job.domain=d.domain) as mx_hosts,
    (SELECT COUNT(*) FROM job JOIN ip6 ON job.host = ip6.host WHERE job.type = 'MX' AND job.domain=d.domain AND (ip6.ip != 'n/a')) as mx_hosts6,
    (SELECT COUNT(*) FROM job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.type = 'NTP' AND job.domain=d.domain AND (ip4.ip || ip6.ip != 'n/an/a')) as ntp_hosts,
    (SELECT COUNT(*) FROM job JOIN ip6 ON job.host = ip6.host WHERE job.type = 'NTP' AND job.domain=d.domain AND (ip6.ip != 'n/a')) as ntp_hosts6,
    (SELECT COUNT(*) FROM job JOIN ip4 ON ip4.host = job.host JOIN tcp ON ip4.ip = tcp.ip WHERE tcp.ip != 'n/a' AND port80  = "True" AND job.type = 'WWW' AND job.domain=d.domain) as http4,
    (SELECT COUNT(*) FROM job JOIN ip6 ON ip6.host = job.host JOIN tcp ON ip6.ip = tcp.ip WHERE tcp.ip != 'n/a' AND port80  = "True" AND job.type = 'WWW' AND job.domain=d.domain) as http6,
    (SELECT COUNT(*) FROM job JOIN ip4 ON ip4.host = job.host JOIN tcp ON ip4.ip = tcp.ip WHERE tcp.ip != 'n/a' AND port443 = "True" AND job.type = 'WWW' AND job.domain=d.domain) as https4,
    (SELECT COUNT(*) FROM job JOIN ip6 ON ip6.host = job.host JOIN tcp ON ip6.ip = tcp.ip WHERE tcp.ip != 'n/a' AND port443 = "True" AND job.type = 'WWW' AND job.domain=d.domain) as https6,
    (SELECT COUNT(*) FROM job JOIN ip4 ON ip4.host = job.host JOIN tcp ON ip4.ip = tcp.ip WHERE tcp.ip != 'n/a' AND port25  = "True" AND job.type = 'MX' AND job.domain=d.domain) as smtp4,
    (SELECT COUNT(*) FROM job JOIN ip6 ON ip6.host = job.host JOIN tcp ON ip6.ip = tcp.ip WHERE tcp.ip != 'n/a' AND port25  = "True" AND job.type = 'MX' AND job.domain=d.domain) as smtp6
    """
    query += "FROM (SELECT DISTINCT domain as domain from job JOIN ip4 ON job.host = ip4.host WHERE tld = ?) as d;"
    c.execute(query, (tld, ))
    penData = {}
    chunk_size = 1000
    chunk_number = 1
    # Loading a chunk at a time reduces the risk of OOM, plus barely affects performance
    domains = c.fetchmany(chunk_size)
    while domains:
        domains   = [(row[0],) + ("ZZ" if row[1] == "n/a" else row[1],) + (row[2:]) for row in domains]
        insertData = [(date,)+row for row in domains]
        mysqlc.executemany("INSERT INTO Domains (date, domain, country, www_hosts, www_hosts6, ns_hosts, ns_hosts6, mx_hosts, mx_hosts6, ntp_hosts, ntp_hosts6, http4, http6, https4, https6, smtp4, smtp6) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", insertData)
        #calculate domain penetration for each type
        for row in domains:
            if row[1] not in penData: penData[row[1]] = [0,0,0,0,0,0]
            country = penData[row[1]]
            country[0] += 1
            if row[3] or row[5] or row[7] or row[9]:
                country[1] += 1
                if row[3]: country[2] += 1
                if row[5]: country[3] += 1
                if row[7]: country[4] += 1
                if row[9]: country[5] += 1
        domains = c.fetchmany(chunk_size)
    #build and insert domain pen for each country
    insertData = [(date,tld,country)+tuple(data) for country, data in penData.items()]
    mysqlc.executemany("INSERT INTO DomainPenetration (date, tld, country, domains, domains6, www, ns, mx, ntp) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)", insertData)

def generateHostData(c, mysqlc, date, tld, feature, screen):
    # Generate HostData
    query =  "select ifnull(ip4.country_code, 'ZZ') as country, COUNT() as hosts,  SUM(ip4.ip != 'n/a' AND ip6.ip == 'n/a') as hosts4, SUM(ip4.ip == 'n/a' AND ip6.ip != 'n/a') as hosts6, SUM(ip4.ip != 'n/a' AND ip6.ip != 'n/a') as dualstack, SUM(ip4.ip == 'n/a' AND ip6.ip == 'n/a') as noip "
    query += "FROM job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.type=? AND job.tld = ? GROUP BY country;"
    c.execute(query, (feature, tld))
    if mysqlc is None:
        return
    for row in c:
        try:
            (country, hosts, hosts4, hosts6, dualstack, noip) = row
            if country == "n/a":
                country_code = "ZZ"
                continue # 2022-02-16 - ZZ should be excluded from stats
                # We don't count noip for WWW or NTP because they were generated by prefixes
                # Easier to run the same query and just reset the noip hosts to 0
                if feature == "NTP" or feature == "WWW":
                    hosts = hosts - noip
                    noip  = 0
            else:
                country_code = country
            mysqlc.execute("INSERT INTO HostData (date, tld, type, country, hosts, hosts4, hosts6, dualstack, noip) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (date,tld,feature, country_code, hosts, hosts4, hosts6, dualstack, noip))
        except Exception as e:
            screen.info("Exception inserting %s into HostData" % str((date,tld,feature)+row))
            screen.info(e)
            raise

def writeCSV(outputFile, output):
    with open(outputFile, 'w') as f:
        writer = csv.writer(f)
        writer.writerows(output)
    f.close()

def processReverse(c, tld, feature, outputDir):
    outputFile='%s/%s_%s.log' %(outputDir, f"reverse_{feature}", tld) # crawls/com/2021-01-01__17-00-00/reverse_MX_com.log
    c.execute("select 'reverse', domain, job.host, ip4.ip, ip6.ip, (SELECT reverse FROM rdns WHERE ip=ip4.ip), (SELECT reverse FROM rdns WHERE ip=ip6.ip) from job NATURAL JOIN ip4 JOIN ip6 ON job.host = ip6.host WHERE job.type=? AND job.tld = ?;", (feature, tld))
    output = c.fetchall()
    writeCSV(outputFile, output)


def processTCP(c, tld, feature, outputDir, port):
    outputFile='%s/%s_%s.log' %(outputDir, f"tcp{port}_{feature}", tld) # crawls/com/2021-01-01__17-00-00/tcp80_WWW_bb.log
    c.execute(f"select 'tcp{port}', domain, job.host, '{port}', ip4.ip, ip6.ip, (SELECT port{port} FROM tcp WHERE ip=ip4.ip), (SELECT port{port} FROM tcp WHERE ip=ip6.ip) from job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.type=? AND job.tld = ?;", (feature, tld))
    output = c.fetchall()
    writeCSV(outputFile, output)

def processIp6Type(c, tld, feature, outputDir):
    outputFile='%s/%s_%s.log' %(outputDir, f"ip6Type_{feature}", tld) # crawls/com/2021-01-01__17-00-00/ip6Type_MX_com.log
    c.execute("select 'ip6Type', domain, job.host, ip6.ip, valid, id, ip6.type from job JOIN ip6 ON job.host = ip6.host WHERE job.type=? AND job.tld = ? AND ip6.ip != 'n/a';", (feature, tld))
    output = c.fetchall()
    writeCSV(outputFile, output)

def processGeoIP(c, tld, feature, outputDir):
    outputFile='%s/%s_%s.log' %(outputDir, f"geoip_{feature}", tld) # crawls/com/2021-01-01__17-00-00/geoip_WWW_com.log
    c.execute("select 'geoip', domain, job.host, ip4.ip, ip6.ip, asn, city, region_name, country_code, longitude, latitude from job JOIN ip4 ON job.host = ip4.host JOIN ip6 ON job.host = ip6.host WHERE job.type=? AND job.tld = ? AND (ip4.ip || ip6.ip != 'n/an/a');", (feature, tld))
    output = c.fetchall()
    writeCSV(outputFile, output)

def processTLS(c, tld, feature, outputDir):
    # The original version of this code hasn't been run since 2010, and only returned/checked IPv4
    # The output is in the format tls, domain, host, ipv4, reachable?, isTLS?
    # Where isTLS is only from STARTTLS
    # In all likelihood, this metric won't be used anyway, but I've added to give another output metric
    # Instead of modifying the CSV to match other metrics (ie. having both IPv4 and IPv6 in the same line)
    # I've kept it backwards compatible and output two lines, one for IPv6, one for IPv4
    # However I didn't output IPv6 if n/a
    outputFile='%s/%s_%s.log' %(outputDir, f"tls_{feature}", tld) # crawls/com/2021-01-01__17-00-00/tls_MX_ws.log
    c.execute("select 'tls', domain, job.host, ip4.ip, port25, starttls FROM job JOIN ip4 ON job.host = ip4.host JOIN tcp ON ip4.ip = tcp.ip WHERE job.type = ? AND job.tld = ? UNION select 'tls', domain, job.host, ip6.ip, port25, starttls FROM job JOIN ip6 ON job.host = ip6.host JOIN tcp ON ip6.ip = tcp.ip WHERE job.type = ? AND ip6.ip != 'n/a' AND job.tld = ?", (feature, tld, feature, tld))
    output = c.fetchall()
    writeCSV(outputFile, output)

def processSOAOutput(c, tld, outputDir, currentRun):
    # This one doesn't use writeCSV because it checks here that it's not just "n/a" 7 times, rather than in MySQL.
    outputFile='%s/%s/%s/%s_%s.log' %(outputDir, tld, currentRun, "soa_NS", tld) # crawls/com/2021-01-01__17-00-00/soa_NS_com.log
    c.execute("select 'soa', host, primaryBySOA, primaryByRank, primaryInHouse, secondary, total, soa FROM soa WHERE tld = ?;", (tld, ))
    output = c.fetchall()
    with open(outputFile, 'w') as f:
        for out in output:
            out = ",".join([str(item) for item in out])
            if out != ",".join(["n/a"]*7):
                f.write(out + "\n")
    f.close()

def processPing(c, tld, onFeatures, outputDir, mysqlc, date, screen):
    # One row per host AND service type; shared NS/MX/WWW hosts must
    # contribute to each service without multiplying their CSV rows.
    c.execute("""CREATE TEMPORARY TABLE tmp_ping AS
        SELECT DISTINCT job.host, job.type, ip4.ip AS ip4, ip6.ip AS ip6,
            ip4.country_code, p4.count,
            p4.min AS min4, CAST(NULLIF(p4.avg, 'n/a') AS REAL) AS avg4,
            p4.max AS max4, p4.mdev AS mdev4,
            p6.min AS min6, CAST(NULLIF(p6.avg, 'n/a') AS REAL) AS avg6,
            p6.max AS max6, p6.mdev AS mdev6
        FROM job JOIN ip4 ON job.host = ip4.host
        JOIN ip6 ON job.host = ip6.host
        JOIN ping p4 ON p4.ip = ip4.ip JOIN ping p6 ON p6.ip = ip6.ip
        WHERE job.tld = ?""", (tld,))
    c.execute("CREATE UNIQUE INDEX tmp_ping_host_type ON tmp_ping(host, type)")
    for feature in onFeatures:
        c.execute("SELECT 'ping', domain, job.host, ip4, ip6, count, COALESCE(min4, 'n/a'), COALESCE(avg4, 'n/a'), COALESCE(max4, 'n/a'), COALESCE(mdev4, 'n/a'), COALESCE(min6, 'n/a'), COALESCE(avg6, 'n/a'), COALESCE(max6, 'n/a'), COALESCE(mdev6, 'n/a') FROM job JOIN tmp_ping ON job.host = tmp_ping.host AND job.type = tmp_ping.type WHERE (ip4 || ip6 != 'n/an/a') AND job.type=? AND job.tld = ?;", (feature, tld))
        outputFile='%s/%s_%s.log' %(outputDir, f"ping_{feature}", tld) # crawls/com/2021-01-01__17-00-00/ping_WWW_com.log
        output = c.fetchall()
        writeCSV(outputFile, output)

    if mysqlc is None:
        c.execute("DROP TABLE tmp_ping")
        return

    c.execute("UPDATE tmp_ping SET country_code = 'ZZ' WHERE country_code == 'n/a';")
    c.execute("DELETE FROM tmp_ping WHERE country_code = 'ZZ'") # 2022-02-16 - ZZ should be excluded from stats

    # I know this is a duplicate loop, but needed the ZZ setting first
    for feature in onFeatures:
        c.execute("SELECT COUNT() as pinghosts, SUM(avg4>avg6) as faster, TOTAL(avg4) as ping4, TOTAL(avg6) as ping6, ifnull(country_code, 'ZZ') as country FROM tmp_ping WHERE avg4 IS NOT NULL AND avg6 IS NOT NULL AND type = ? GROUP BY country_code;", (feature, ))
        for row in c:
            try:
                mysqlc.execute("UPDATE HostData SET pinghosts=%s, faster=%s, ping4=%s, ping6=%s WHERE country=%s AND date=%s AND tld=%s AND type=%s", row + (date,tld,feature))
            except Exception as e:
                screen.info("Exception inserting %s into HostData" % str(row[0:-1]+(date,tld,feature)))
                raise

    query =   "SELECT d.domain, "
    query += "(SELECT IFNULL(SUM(avg4>avg6),0) as faster FROM job JOIN tmp_ping ON job.host = tmp_ping.host AND job.type = tmp_ping.type WHERE job.domain=d.domain AND avg4 IS NOT NULL AND avg6 IS NOT NULL) as faster, "
    query += "(SELECT IFNULL(SUM(avg6)/NULLIF(SUM(avg4), 0),0) as pingratio FROM job JOIN tmp_ping ON job.host = tmp_ping.host AND job.type = tmp_ping.type WHERE job.domain=d.domain AND avg4 IS NOT NULL AND avg6 IS NOT NULL) as pingratio "
    query += "FROM (SELECT domain as domain from job WHERE job.tld = ?) as d;"
    c.execute(query, (tld, ))
    updateData = c.fetchall()
    updateData = list(set([x for x in updateData])) # There are duplicates, more efficient to de-duplicate here than with DISTINCT
    updateData = [(row[1:]) + (row[0],) + (date,) for row in updateData]
    try:
        mysqlc.executemany("UPDATE Domains SET faster = %s, pingratio = %s WHERE domain = %s AND date = %s", updateData)
    except Exception as e:
        screen.info("Exception " + str(e) + " inserting into Domains")
        raise
    updateData = None
    c.execute("DROP TABLE tmp_ping")

def processPath(c, tld, onFeatures, outputDir, mysqlc, date, screen):
    c.execute("""CREATE TEMPORARY TABLE tmp_path AS
        SELECT DISTINCT job.host, job.type, ip4.ip AS ip4, ip6.ip AS ip6,
            ip4.country_code, p4.mtu AS mtu4,
            CAST(NULLIF(p4.hops, 'n/a') AS INTEGER) AS hops4, p4.path AS path4,
            p6.mtu AS mtu6, CAST(NULLIF(p6.hops, 'n/a') AS INTEGER) AS hops6,
            p6.path AS path6
        FROM job JOIN ip4 ON job.host = ip4.host
        JOIN ip6 ON job.host = ip6.host
        JOIN tracert p4 ON p4.ip = ip4.ip JOIN tracert p6 ON p6.ip = ip6.ip
        WHERE job.tld = ?""", (tld,))
    c.execute("CREATE UNIQUE INDEX tmp_path_host_type ON tmp_path(host, type)")
    for feature in onFeatures:
        c.execute("SELECT 'path', domain, job.host, ip4, ip6, COALESCE(mtu4, 'n/a'), COALESCE(hops4, 'n/a'), COALESCE(hops4, 'n/a'), COALESCE(path4, 'n/a'), COALESCE(mtu6, 'n/a'), COALESCE(hops6, 'n/a'), COALESCE(hops6, 'n/a'), COALESCE(path6, 'n/a') FROM job JOIN tmp_path ON job.host = tmp_path.host AND job.type = tmp_path.type WHERE (ip4 || ip6 != 'n/an/a') AND job.type=? AND job.tld = ?;", (feature, tld))
        outputFile='%s/%s_%s.log' %(outputDir, f"path_{feature}", tld) # crawls/com/2021-01-01__17-00-00/path_WWW_com.log
        output = c.fetchall()
        writeCSV(outputFile, output)

    if mysqlc is None:
        c.execute("DROP TABLE tmp_path")
        return

    c.execute("UPDATE tmp_path SET country_code = 'ZZ' WHERE country_code == 'n/a';")
    c.execute("DELETE FROM tmp_path WHERE country_code = 'ZZ'") # 2022-02-16 - ZZ should be excluded from stats

    for feature in onFeatures:
        c.execute("SELECT COUNT() as pathhosts, SUM(hops4>hops6) as fewer, SUM(hops4) as hops4, SUM(hops6) as hops6, ifnull(country_code, 'ZZ') as country FROM tmp_path WHERE hops4 IS NOT NULL AND hops6 IS NOT NULL AND type = ? GROUP BY country_code;", (feature, ))
        for row in c:
            try:
                mysqlc.execute("UPDATE HostData SET pathhosts=%s, fewer=%s, hops4=%s, hops6=%s WHERE country=%s AND date=%s AND tld=%s AND type=%s", row + (date,tld,feature))
            except Exception as e:
                screen.info("Exception inserting %s into HostData" % str(row[0:-1]+(date,tld,feature)))
                raise

    query =   "SELECT d.domain, "
    query +=  "(SELECT IFNULL(SUM(hops4>hops6),0) as fewer FROM job JOIN tmp_path ON job.host = tmp_path.host AND job.type = tmp_path.type WHERE job.domain=d.domain AND hops4 IS NOT NULL AND hops6 IS NOT NULL) as fewer, "
    query +=  "(SELECT IFNULL(TOTAL(hops6)/NULLIF(TOTAL(hops4), 0), 0) as hopratio FROM job JOIN tmp_path ON job.host = tmp_path.host AND job.type = tmp_path.type WHERE job.domain=d.domain AND hops4 IS NOT NULL AND hops6 IS NOT NULL) as hopratio "
    query += "FROM (SELECT domain as domain from job WHERE job.tld = ?) as d;"
    c.execute(query, (tld, ))
    updateData = c.fetchall()
    updateData = list(set([x for x in updateData]))
    updateData = [(row[1:]) + (row[0],) + (date,) for row in updateData]
    try:
        mysqlc.executemany("UPDATE Domains SET fewer = %s, hopratio = %s WHERE domain = %s AND date = %s", updateData)
    except Exception as e:
        screen.info("Exception " + str(e) + " inserting into Domains")
        raise
    updateData = None
    c.execute("DROP TABLE tmp_path")
