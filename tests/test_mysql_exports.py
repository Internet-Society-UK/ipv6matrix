"""Integration tests use a disposable database, never an existing crawl database."""
import configparser
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import mysql.connector

import output
import utils


@unittest.skipUnless(os.environ.get('MYSQL_TEST_HOST'), 'MYSQL_TEST_HOST is not configured')
class MySQLExportTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.conn = utils.create_dns_table(self.path / 'ips.db')
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            INSERT INTO job VALUES ('WWW', 'fixture.com', 'www.fixture.com', 0, 'com');
            INSERT INTO ip4 (host, ip, country_code) VALUES ('www.fixture.com', '192.0.2.1', 'GB');
            INSERT INTO ip6 (host, ip) VALUES ('www.fixture.com', '2001:db8::1');
            INSERT INTO tcp VALUES ('192.0.2.1', 'False', 'True', 'True', 'False');
            INSERT INTO tcp VALUES ('2001:db8::1', 'False', 'True', 'True', 'False');
            INSERT INTO ping VALUES ('192.0.2.1', 5, 1, 10, 15, 2);
            INSERT INTO ping VALUES ('2001:db8::1', 5, 2, 20, 30, 3);
            INSERT INTO tracert VALUES ('192.0.2.1', 1500, 10, 'v4');
            INSERT INTO tracert VALUES ('2001:db8::1', 1500, 5, 'v6');
        """)
        self.credentials = {
            'host': os.environ['MYSQL_TEST_HOST'],
            'port': int(os.environ.get('MYSQL_TEST_PORT', '3306')),
            'user': os.environ.get('MYSQL_TEST_USER', 'root'),
            'password': os.environ.get('MYSQL_TEST_PASSWORD', ''),
        }
        self.admin = mysql.connector.connect(**self.credentials, autocommit=True)
        self.addCleanup(self.admin.close)
        self.database = 'ipv6matrix_test_' + uuid.uuid4().hex
        with self.admin.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE `{self.database}`')
        self.addCleanup(self.drop_database)
        self.db = mysql.connector.connect(**self.credentials, database=self.database, autocommit=True)
        self.addCleanup(self.db.close)
        self.execute_script(Path(__file__).resolve().parents[1] / 'webserver/ipv6matrix.sql')
        self.config = configparser.ConfigParser()
        self.config.read_dict({'mysql': {
            'enabled': 'yes', 'mysql_host': self.credentials['host'],
            'mysql_user': self.credentials['user'], 'mysql_pass': self.credentials['password'],
            'mysql_db': self.database,
        }})

    def drop_database(self):
        with self.admin.cursor() as cursor:
            cursor.execute(f'DROP DATABASE `{self.database}`')

    def execute_script(self, path):
        with self.db.cursor() as cursor:
            sql = '\n'.join(line for line in path.read_text().splitlines()
                            if not line.lstrip().startswith('--'))
            for statement in sql.split(';'):
                if statement.strip():
                    cursor.execute(statement)

    def export(self):
        # Allow integration services published on a non-default local port.
        connect = mysql.connector.connect
        with patch('output.mysql.connector.connect', side_effect=lambda **kw: connect(**kw, port=self.credentials['port'])):
            output.processOutput(self.conn, str(self.path), '2026-12-02__01-00-00',
                                 ['WWW'], self.config, {'com'}, ['ping', 'path'], logging.getLogger('mysql-tests'))

    def count(self, table):
        with self.db.cursor() as cursor:
            cursor.execute(f'SELECT COUNT(*) FROM {table}')
            return cursor.fetchone()[0]

    def test_export_is_committed_once_and_resume_skips_completed_tld(self):
        self.export()
        self.export()
        for table in ('Domains', 'DomainPenetration', 'HostData', 'CrawlExports'):
            self.assertEqual(self.count(table), 1, table)
        self.assertEqual(self.count('Reachability'), 2)

    def test_export_failure_rolls_back_data_and_checkpoint_then_retries(self):
        with patch('output.generateDomains', side_effect=RuntimeError('fixture export failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture export failure'):
                self.export()
        for table in ('Domains', 'DomainPenetration', 'HostData', 'Reachability', 'CrawlExports'):
            self.assertEqual(self.count(table), 0, table)
        self.export()
        self.assertEqual(self.count('CrawlExports'), 1)

    def test_rejects_nontransactional_schema_before_writing(self):
        with self.db.cursor() as cursor:
            cursor.execute('ALTER TABLE HostData ENGINE=MyISAM')
        with self.assertRaisesRegex(RuntimeError, 'InnoDB'):
            self.export()
        self.assertEqual(self.count('Reachability'), 0)

    def test_migration_upgrades_legacy_schema(self):
        with self.db.cursor() as cursor:
            cursor.execute('DROP TABLE CrawlExports')
            for table in ('Domains', 'DomainPenetration', 'Reachability'):
                cursor.execute(f'ALTER TABLE {table} DROP PRIMARY KEY')
            for table in ('Domains', 'DomainPenetration', 'Reachability', 'HostData'):
                cursor.execute(f'ALTER TABLE {table} ENGINE=MyISAM')
        self.execute_script(Path(__file__).resolve().parents[1] / 'webserver/migrations/001_transactional_exports.sql')
        self.export()
        self.assertEqual(self.count('CrawlExports'), 1)


if __name__ == '__main__':
    unittest.main()
