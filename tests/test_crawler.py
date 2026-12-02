import asyncio
import configparser
from contextlib import closing
import csv
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from dns.exception import Timeout

import engine
import ipv6crawl
import output
import processIP
import utils


class CrawlerTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.conn = utils.create_dns_table(self.path / 'ips.db')
        self.addCleanup(self.conn.close)
        self.log = logging.getLogger('crawler-tests')
        self.config = configparser.ConfigParser()
        self.config.read_dict({
            'domain': {'chunk_size': '10', 'semaphore': '2', 'blacklist': str(self.path / 'blacklist')},
            'WWW': {'prefixes': 'www,www6'},
            'NTP': {'prefixes': 'ntp,time'},
            'mysql': {'enabled': 'no'},
        })
        (self.path / 'blacklist').write_text('')
        (self.path / 'domains').write_text('fixture.com\n')

    def run_features(self, features):
        return engine.runFeatures(('fixture', self.path / 'domains'), features, self.log, self.config, self.conn)

    def add_host(self, host='www.fixture.com', types=('WWW',), avg4='10', avg6='20'):
        self.conn.executemany('INSERT INTO job VALUES (?, ?, ?, 0, ?)',
                              [(kind, 'fixture.com', host, 'com') for kind in types])
        self.conn.execute("INSERT INTO ip4 (host, ip, country_code) VALUES (?, '192.0.2.1', 'GB')", (host,))
        self.conn.execute("INSERT INTO ip6 (host, ip) VALUES (?, '2001:db8::1')", (host,))
        self.conn.executemany('INSERT INTO ping VALUES (?, 5, ?, ?, ?, ?)', [
            ('192.0.2.1', '1', avg4, '15', '2'),
            ('2001:db8::1', '2', avg6, '30', '3'),
        ])
        self.conn.executemany('INSERT INTO tracert VALUES (?, 1500, ?, ?)', [
            ('192.0.2.1', '10', 'v4-path'), ('2001:db8::1', '5', 'v6-path'),
        ])
        self.conn.executemany('INSERT INTO tcp VALUES (?, ?, ?, ?, ?)', [
            ('192.0.2.1', 'True', 'True', 'True', 'False'),
            ('2001:db8::1', 'True', 'True', 'True', 'False'),
        ])
        self.conn.commit()

    def test_resume_partial_www_without_ntp(self):
        self.conn.execute("INSERT INTO job VALUES ('WWW', 'fixture.com', 'www.fixture.com', 0, 'com')")
        self.conn.commit()
        self.run_features(['WWW'])
        self.run_features(['WWW'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM job').fetchone()[0], 2)
        self.assertEqual(self.conn.execute('SELECT * FROM feature_state').fetchall(), [('fixture.com', 'WWW')])

    def test_partial_ntp_does_not_skip_other_features(self):
        self.conn.execute("INSERT INTO job VALUES ('NTP', 'fixture.com', 'ntp.fixture.com', 0, 'com')")
        self.conn.commit()
        self.run_features(['WWW', 'NTP'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM job').fetchone()[0], 4)

    def test_failed_chunk_rolls_back_jobs_and_checkpoint(self):
        async def failing_record(domain, kind, resolver, cursor, semaphore):
            cursor.execute('INSERT INTO job VALUES (?, ?, ?, 0, ?)', (kind, domain, 'partial', 'com'))
            raise sqlite3.OperationalError('fixture write failure')

        with patch('engine.Resolver'), patch('engine.checkResolver', new=AsyncMock()), patch('engine.getRecords', failing_record):
            with self.assertRaises(sqlite3.OperationalError):
                self.run_features(['MX'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM job').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM feature_state').fetchone()[0], 0)

    def test_transient_dns_failure_does_not_checkpoint_absence(self):
        resolver = SimpleNamespace(resolve=AsyncMock(side_effect=Timeout()))
        with patch('engine.Resolver', return_value=resolver), patch('engine.checkResolver', new=AsyncMock()):
            with self.assertRaises(Timeout):
                self.run_features(['MX'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM feature_state').fetchone()[0], 0)

    def test_all_input_tlds_are_exported(self):
        def records(in_file, *args):
            tld = in_file[0]
            self.conn.execute('INSERT INTO job VALUES (?, ?, ?, 0, ?)', ('WWW', 'fixture.' + tld, 'www.fixture.' + tld, tld))
            return {tld}

        with patch('ipv6crawl.runFeatures', side_effect=records), patch('ipv6crawl.processIPs'):
            tlds = ipv6crawl.collectCrawlData([('com', 'a'), ('uk', 'b')], ['WWW'], self.log, self.config, self.conn, [])
        self.assertEqual(tlds, {'com', 'uk'})

    def test_empty_input_is_explicit(self):
        with self.assertRaisesRegex(ValueError, 'No input files'):
            ipv6crawl.collectCrawlData([], [], self.log, self.config, self.conn, [])

    def test_run_id_survives_reopening_database(self):
        self.assertEqual(utils.get_or_create_run_id(self.conn, 'first'), 'first')
        with closing(sqlite3.connect(self.path / 'ips.db')) as reopened:
            self.assertEqual(utils.get_or_create_run_id(reopened, 'later'), 'first')

    def test_geoip_uses_latitude_and_preserves_zero(self):
        self.conn.execute("INSERT INTO ip4 (host, ip) VALUES ('fixture', '192.0.2.1')")
        city = SimpleNamespace(city=SimpleNamespace(name='Fixture'),
            subdivisions=SimpleNamespace(most_specific=SimpleNamespace(name='Region')),
            country=SimpleNamespace(iso_code='GB'), location=SimpleNamespace(longitude=0, latitude=51.5))
        asn = SimpleNamespace(autonomous_system_number=1, autonomous_system_organization='Fixture')
        processIP.updateGeoIPs(self.conn, None, SimpleNamespace(asn=lambda _: asn), SimpleNamespace(city=lambda _: city))
        self.assertEqual(self.conn.execute('SELECT longitude, latitude FROM ip4').fetchone(), (0, 51.5))

    def test_ipv6_classifies_the_selected_address(self):
        class Answer:
            def __init__(self, address):
                self.address = address

            def to_text(self):
                return self.address

        resolver = SimpleNamespace(resolve=AsyncMock(side_effect=[
            [Answer('192.0.2.1')], [Answer('2001:db8::1')],
        ]))
        with patch('processIP.getIPV6Subnet', return_value=(True, 'fixture', 'test')) as classify:
            asyncio.run(processIP.get_ips('fixture', resolver, asyncio.Semaphore(1), self.conn, {}, {}, ['ip6Type']))
        classify.assert_called_once_with('2001:db8::1', {}, {})

    def test_failed_ping_is_null_and_uses_actual_count(self):
        with patch('processIP.async_ping', new=AsyncMock(return_value=SimpleNamespace(
            packet_loss=1, address='192.0.2.1', packets_sent=3))):
            self.assertEqual(asyncio.run(processIP.ping_ip('192.0.2.1', 3)), ['192.0.2.1', 3, None, None, None, None])

    def test_ping_exports_maximum_and_counts_shared_service_types(self):
        self.add_host(types=('WWW', 'MX'))
        mysql = RecordingCursor()
        output.processPing(self.conn.cursor(), 'com', ['WWW', 'MX'], str(self.path), mysql, '2026-12-02', self.log)
        updates = [(sql, args) for sql, args in mysql.calls if 'HostData' in sql]
        self.assertEqual({args[-1] for _, args in updates}, {'WWW', 'MX'})
        self.assertTrue(all(args[:4] == (1, 0, 10.0, 20.0) for _, args in updates))
        for kind in ('WWW', 'MX'):
            with (self.path / f'ping_{kind}_com.log').open() as stream:
                rows = list(csv.reader(stream))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][12], '30.0')

    def test_unreachable_ping_is_excluded_from_comparisons(self):
        for missing in ('n/a', None):
            with self.subTest(missing=missing):
                self.conn.execute('DELETE FROM job')
                self.conn.execute('DELETE FROM ip4')
                self.conn.execute('DELETE FROM ip6')
                self.conn.execute("DELETE FROM ping WHERE ip != 'n/a'")
                self.conn.execute("DELETE FROM tracert WHERE ip != 'n/a'")
                self.conn.execute("DELETE FROM tcp WHERE ip != 'n/a'")
                self.add_host(avg4=missing)
                mysql = RecordingCursor()
                output.processPing(self.conn.cursor(), 'com', ['WWW'], str(self.path), mysql, '2026-12-02', self.log)
                self.assertFalse(any('HostData' in sql for sql, _ in mysql.calls))
                domain_updates = next(args for sql, args in mysql.calls if 'UPDATE Domains' in sql)
                self.assertEqual(domain_updates, [(0, 0, 'fixture.com', '2026-12-02')])

    def test_path_counts_shared_service_types(self):
        self.add_host(types=('WWW', 'MX'))
        mysql = RecordingCursor()
        output.processPath(self.conn.cursor(), 'com', ['WWW', 'MX'], str(self.path), mysql, '2026-12-02', self.log)
        updates = [args for sql, args in mysql.calls if 'HostData' in sql]
        self.assertEqual({args[-1] for args in updates}, {'WWW', 'MX'})
        self.assertTrue(all(args[:4] == (1, 1, 10, 5) for args in updates))

    def test_csv_export_can_be_repeated_without_mysql(self):
        self.add_host()
        for _ in range(2):
            output.processOutput(self.conn, str(self.path), '2026-12-02__01-00-00', ['WWW'], self.config, {'com'}, ['ping', 'path'], self.log)
        self.assertTrue((self.path / 'com/2026-12-02__01-00-00/ping_WWW_com.log').exists())

    def mysql_fixture(self, completed=()):
        self.config['mysql'].update({'enabled': 'yes', 'mysql_host': 'fixture',
            'mysql_user': 'fixture', 'mysql_pass': 'fixture', 'mysql_db': 'fixture'})
        database = MagicMock()
        cursor = database.cursor.return_value
        cursor.__iter__.side_effect = [
            iter((name, 'InnoDB') for name in ('Domains', 'DomainPenetration', 'HostData', 'Reachability', 'CrawlExports')),
            iter((tld,) for tld in completed),
        ]
        return database, cursor

    def test_export_error_rolls_back_and_closes_connections(self):
        database, cursor = self.mysql_fixture()
        with patch('output.mysql.connector.connect', return_value=database), patch('output.exportTld', side_effect=RuntimeError('fixture failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture failure'):
                output.processOutput(self.conn, str(self.path), '2026-12-02__01-00-00', ['WWW'], self.config, {'com'}, [], self.log)
        database.rollback.assert_called_once()
        database.commit.assert_not_called()
        database.close.assert_called_once()
        cursor.close.assert_called_once()
        self.assertFalse(any('INSERT INTO CrawlExports' in call.args[0] for call in cursor.execute.call_args_list))

    def test_export_commits_checkpoint_after_data_and_skips_completed_tlds(self):
        for completed in ((), ('com',)):
            database, cursor = self.mysql_fixture(completed)
            with patch('output.mysql.connector.connect', return_value=database), patch('output.exportTld') as export:
                output.processOutput(self.conn, str(self.path), '2026-12-02__01-00-00', ['WWW'], self.config, {'com'}, [], self.log)
            self.assertEqual(export.call_count, 0 if completed else 1)
            self.assertEqual(database.commit.call_count, 0 if completed else 1)
            database.rollback.assert_not_called()
            if not completed:
                self.assertEqual(cursor.execute.call_args.args[1], ('2026-12-02__01-00-00', 'com', '2026-12-02'))

    def test_config_expands_home_and_uses_modern_parser(self):
        (self.path / 'config.props').write_text('[features]\nWWW=on\n')
        with patch.dict('os.environ', {'HOME': str(self.path)}):
            self.assertEqual(utils.loadConfig('~/config.props').get('features', 'WWW'), 'on')


class RecordingCursor:
    def __init__(self):
        self.calls = []

    def execute(self, query, args):
        self.calls.append((query, args))

    def executemany(self, query, args):
        self.calls.append((query, args))


if __name__ == '__main__':
    unittest.main()
