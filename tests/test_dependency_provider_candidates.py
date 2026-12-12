"""Virtual providers retain alternatives, installed identity and transaction rollback."""
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import Mock
from modules.capture_services.openwrt.dependency_resolution import InstalledPackages, resolve_packages
from modules.capture_services.openwrt.signal_package_feed import parse_packages_index
from modules.capture_services.openwrt.signal_manager import SignalError
from tests.test_dependency_providers import package


class ProviderCandidateTests(unittest.TestCase):
    def index(self):
        legacy = package('miniupnpd-iptables', depends=('helper', 'ip6tables'), provides=('miniupnpd',))
        nft = package('miniupnpd-nftables', depends=('libnftnl11',), provides=('miniupnpd',))
        ui = package('luci-app-upnp', depends=('miniupnpd',))
        return {p.name:p for p in (legacy, nft, ui, package('helper'), package('libnftnl11'))} | {'miniupnpd':legacy}

    def test_unavailable_first_provider_rolls_back_and_uses_complete_second(self):
        index = self.index()
        result = resolve_packages(index, ('luci-app-upnp',), InstalledPackages({'firewall4':'1'}))
        self.assertEqual([p.name for p in result], ['libnftnl11','miniupnpd-nftables','luci-app-upnp'])
        self.assertNotIn('helper', [p.name for p in result])

    def test_installed_second_provider_is_reused_without_its_dependency_download(self):
        index = self.index()
        del index['libnftnl11']
        result = resolve_packages(index, ('luci-app-upnp',), InstalledPackages({'miniupnpd-nftables':'1'}))
        self.assertEqual([p.name for p in result], ['luci-app-upnp'])

    def test_planned_second_provider_is_reused_by_virtual_root(self):
        result = resolve_packages(self.index(), ('miniupnpd-nftables','luci-app-upnp'), set())
        self.assertEqual([p.name for p in result], ['libnftnl11','miniupnpd-nftables','luci-app-upnp'])

    def test_installed_first_provider_keeps_legacy_backend(self):
        result = resolve_packages(self.index(), ('luci-app-upnp',), {'miniupnpd-iptables'})
        self.assertEqual([p.name for p in result], ['luci-app-upnp'])

    def test_conflicting_first_provider_cannot_replace_existing_program(self):
        index = self.index()
        index['miniupnpd-iptables'] = index['miniupnpd'] = replace(index['miniupnpd'], conflicts=('existing',))
        result = resolve_packages(index, ('luci-app-upnp',), {'existing'})
        self.assertEqual([p.name for p in result], ['libnftnl11','miniupnpd-nftables','luci-app-upnp'])

    def test_no_candidate_with_complete_closure_is_a_failure(self):
        index = self.index()
        del index['libnftnl11']
        with self.assertRaises(ValueError):
            resolve_packages(index, ('luci-app-upnp',), set())

    def test_cancelled_version_probe_is_never_swallowed_as_candidate_failure(self):
        index = self.index()
        index['luci-app-upnp'] = package('luci-app-upnp', depends=('miniupnpd (>= 1)',))
        error = SignalError('cancelled','version query cancelled')
        with self.assertRaises(SignalError) as caught:
            resolve_packages(index, ('luci-app-upnp',), set(), Mock(side_effect=error))
        self.assertIs(caught.exception,error)

    def test_installed_provider_version_is_not_replaced_by_feed_version(self):
        index = self.index()
        index['luci-app-upnp'] = package('luci-app-upnp', depends=('miniupnpd (>= 2)',))
        check = Mock(side_effect=lambda actual, op, expected: actual == '3')
        result = resolve_packages(index, ('luci-app-upnp',), InstalledPackages({'miniupnpd-nftables':'3'}),check)
        self.assertEqual([p.name for p in result],['luci-app-upnp'])
        self.assertEqual(check.call_args.args,('3','>=','2'))

    def test_parser_keeps_both_real_providers_for_resolver(self):
        rows=[]
        for name,depends,provides in [('miniupnpd-iptables','ip6tables','miniupnpd'),
                                      ('miniupnpd-nftables','','miniupnpd'),
                                      ('luci-app-upnp','miniupnpd','')]:
            rows.append('Package: '+name+'\nVersion: 1\nFilename: '+name+'.ipk\nSize: 1\nSHA256sum: '+'a'*64+'\nDepends: '+depends+'\nProvides: '+provides+'\n')
        index=parse_packages_index('\n'.join(rows),'https://fixture/Packages')
        result=resolve_packages(index,('luci-app-upnp',),set())
        self.assertEqual([p.name for p in result],['miniupnpd-nftables','luci-app-upnp'])


if __name__ == '__main__':
    unittest.main()
