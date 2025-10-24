# Copyright 2025 Red Hat, Inc.
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

import threading
from unittest import mock

import netaddr

from neutron.agent.linux import ip_lib
from neutron.agent.ovn.extensions.bgp import bridge
from neutron.agent.ovsdb import impl_idl
from neutron.common import utils
from neutron.services.bgp import ovn as bgp_ovn
from neutron.tests.common.exclusive_resources import ip_network
from neutron.tests.common import net_helpers
from neutron.tests.functional.services import bgp as base


class FakeAgentApi:
    def __init__(self, sb_idl):
        self.sb_idl = sb_idl
        self.ovs_idl = impl_idl.api_factory()


class FakeBgpAgentApi:
    def __init__(self, sb_idl):
        self.agent_api = FakeAgentApi(sb_idl)
        self.chassis_peer_connections = None

    def add_chassis_peer_connections(self, peer_connection):
        self.chassis_peer_connections = peer_connection


class BgpTestCaseWithIdls(base.BaseBgpIDLTestCase):
    schemas = ['OVN_Southbound']

    def setUp(self):
        bgp_ovn.OvnSbIdl.tables = ('Port_Binding',)
        try:
            super().setUp()
        finally:
            bgp_ovn.OvnSbIdl.tables = bgp_ovn.OVN_SB_TABLES


class BgpConnectionTestHelper(BgpTestCaseWithIdls):
    def setUp(self):
        super().setUp()
        test_network = self.useFixture(
            ip_network.ExclusiveIPNetwork(
                '240.0.0.0', '240.255.255.255', '30')).network

        self.test_bridge = self.useFixture(
            net_helpers.OVSBridgeFixture()).bridge

        local_port = ip_lib.IPDevice(self.test_bridge.br_name)

        self.remote_namespace = self.useFixture(
            net_helpers.NamespaceFixture()).name
        remote_port = self.useFixture(
            net_helpers.OVSPortFixture(
                self.test_bridge, namespace=self.remote_namespace)).port

        usable_ips = list(test_network.iter_hosts())
        self.local_ip = netaddr.IPNetwork(
            f"{usable_ips[0]}/{test_network.prefixlen}")
        self.remote_ip = netaddr.IPNetwork(
            f"{usable_ips[1]}/{test_network.prefixlen}")

        local_port.addr.add(str(self.local_ip))
        remote_port.addr.add(str(self.remote_ip))

        local_port.link.set_up()
        remote_port.link.set_up()

        self.test_bgp_port = net_helpers.get_free_namespace_port(
            protocol=net_helpers.NetcatTester.TCP,
            namespace=None
        )
        mock.patch.object(bridge, 'get_bgp_protocol_port_number',
                          return_value=self.test_bgp_port).start()

    def establish_bgp_connection(self, src_port, dst_port):
        nc_tester = net_helpers.NetcatTester(
            client_namespace=None,
            server_namespace=self.remote_namespace,
            address=str(self.remote_ip.ip),
            src_port=src_port,
            dst_port=dst_port,
            protocol=net_helpers.NetcatTester.TCP,
        )
        self.addCleanup(nc_tester.stop_processes)
        nc_tester.establish_connection()


class FindBgpConnectionsTestCase(BgpConnectionTestHelper):
    def _test_find_bgp_connections_helper(self, src_port, dst_port):
        self.establish_bgp_connection(src_port, dst_port)

        found_peers = bridge._find_bgp_connections([self.local_ip])

        self.assertEqual(1, len(found_peers))
        self.assertEqual(str(self.local_ip), found_peers[0][0])
        self.assertEqual(str(self.remote_ip.ip), found_peers[0][1])

    def test_find_bgp_connections_dst_port(self):
        self._test_find_bgp_connections_helper(
            src_port=None,
            dst_port=self.test_bgp_port,
        )

    def test_find_bgp_connections_src_port(self):
        remote_port = net_helpers.get_free_namespace_port(
            protocol=net_helpers.NetcatTester.TCP,
            namespace=None
        )
        self._test_find_bgp_connections_helper(
            src_port=self.test_bgp_port,
            dst_port=remote_port,
        )


class BGPChassisBridgeConnectionTestCase(BgpConnectionTestHelper):
    def setUp(self):
        super().setUp()
        self.addCleanup(self._cleanup)
        self.ovs_api = impl_idl.api_factory()
        fake_nic = self.useFixture(net_helpers.VethFixture()).ports[0]
        self.ovs_api.add_port(self.test_bridge.br_name, fake_nic.name).execute(
            check_error=True)

        self.bgp_bridge = bridge.BGPChassisBridge(
            FakeBgpAgentApi(self.sb_api),
            self.test_bridge.br_name)

    def _cleanup(self):
        if hasattr(self, 'bgp_bridge'):
            self.bgp_bridge.stop_bgp_discovery_event.set()

    def test_bgp_discovery(self):
        bgp_agent = self.bgp_bridge.bgp_agent_api
        self.bgp_bridge.discover_bgp_peer_in_thread()
        self.assertIsNone(bgp_agent.chassis_peer_connections)

        self.establish_bgp_connection(
            src_port=None, dst_port=self.test_bgp_port)

        expected = (
            f"{self.test_bridge.br_name};{self.local_ip};{self.remote_ip.ip}")
        utils.wait_until_true(
            lambda: bgp_agent.chassis_peer_connections == expected,
            sleep=0.1,
            timeout=10,
            exception=Exception("Expected peer connection not found"))

    def test_stopping_bgp_discovery_thread(self):
        current_number_of_threads = threading.active_count()
        self.bgp_bridge.discover_bgp_peer_in_thread()
        self.assertEqual(
            current_number_of_threads + 1, threading.active_count())

        self.bgp_bridge.stop_bgp_peer_discovery_thread()

        utils.wait_until_true(
            lambda: threading.active_count() == current_number_of_threads,
            sleep=0.1,
            timeout=10,
            exception=Exception("BGP discovery thread not stopped"))


class BGPChassisBridgeTestCase(BgpTestCaseWithIdls):
    def setUp(self):
        super().setUp()
        self.ovs_api = impl_idl.api_factory()
        self.test_bridge = self.useFixture(
            net_helpers.OVSBridgeFixture()).bridge

        patch_bridge = self.useFixture(
            net_helpers.OVSBridgeFixture()).bridge

        self.fake_nic = self.useFixture(net_helpers.VethFixture()).ports[0]

        with self.ovs_api.transaction(check_error=True) as txn:
            txn.add(self.ovs_api.add_port(
                self.test_bridge.br_name,
                'bgp-patch-port', type='patch',
                options={'peer': 'peer-patch-port'}))
            txn.add(self.ovs_api.add_port(
                patch_bridge.br_name,
                'peer-patch-port', type='patch',
                options={'peer': 'bgp-patch-port'}))
            txn.add(self.ovs_api.add_port(
                self.test_bridge.br_name, self.fake_nic.name))

        self.bgp_bridge = bridge.BGPChassisBridge(
            FakeBgpAgentApi(self.sb_api),
            self.test_bridge.br_name)

        # Wait for OVS to assign the patch port an ofport
        utils.wait_until_true(
            lambda: (self.bgp_bridge._get_bridge_patch_port_ofport()
                     is not None),
            sleep=0.1,
            timeout=5,
            exception=Exception("Patch port ofport not found"))

    @staticmethod
    def _dump_flows(bridge):
        flows_str = bridge.ovs_bridge.dump_flows_for()
        return flows_str.splitlines() if flows_str else []

    def test_bridge_ifaces(self):
        expected_names = ['bgp-patch-port', self.fake_nic.name]
        ifaces = self.bgp_bridge.bridge_ifaces()
        observed_names = [iface['name'] for iface in ifaces]
        self.assertCountEqual(expected_names, observed_names)

    def test__get_bridge_ofports_per_type(self):
        for type in ['patch', '']:
            ofports = self.bgp_bridge._get_bridge_ofports_per_type(type)
            self.assertEqual(1, len(ofports))

    def test__get_bridge_patch_port_ofport(self):
        ofport = self.bgp_bridge._get_bridge_patch_port_ofport()
        self.assertGreater(ofport, 0)

    def test_configure_flows_complete_has_all_expected_flows(self):
        self.bgp_bridge.bgp_agent_api.host_ips = [
            netaddr.IPNetwork('172.16.1.1/30'),
            netaddr.IPNetwork('2001:db8::1/64'),
            netaddr.IPNetwork('192.168.1.10/32'),
            netaddr.IPNetwork('10.0.0.1/32'),
            netaddr.IPNetwork('2001:db8:eee::1/128'),
        ]

        self.bgp_bridge.lrp_mac = "aa:bb:cc:dd:ee:ff"

        self.bgp_bridge.configure_flows()

        flows = self._dump_flows(self.bgp_bridge)
        flow_strings = ' '.join(flows)

        # 1. ARP and ICMPv6 flows
        self.assertIn('arp actions=NORMAL', flow_strings)
        self.assertIn('icmp6,icmp_type=133 actions=NORMAL',
                        flow_strings)
        self.assertIn('icmp6,icmp_type=134 actions=NORMAL',
                        flow_strings)
        self.assertIn('icmp6,icmp_type=135 actions=NORMAL',
                        flow_strings)
        self.assertIn('icmp6,icmp_type=136 actions=NORMAL',
                        flow_strings)

        # 2. Host IP flows (IPv4)
        self.assertIn('nw_dst=192.168.1.10 actions=NORMAL', flow_strings)
        self.assertIn('nw_dst=10.0.0.1 actions=NORMAL', flow_strings)

        # 3. Host IP flows (IPv6)
        self.assertIn('ipv6_dst=2001:db8:eee::1 actions=NORMAL', flow_strings)
        self.assertIn('ipv6_dst=2001:db8::1 actions=NORMAL', flow_strings)

        # 4. IPv6 link-local traffic
        self.assertIn('ipv6_dst=fe80::/64 actions=NORMAL', flow_strings)

        # 5. Default flow
        self.assertIn('priority=0 actions=NORMAL', flow_strings)

        # 6. LRP MAC rewrite flow
        self.assertIn(
            f"in_port={self.bgp_bridge.nic_ofport} actions="
            f"mod_dl_dst:aa:bb:cc:dd:ee:ff,"
            f"output:{self.bgp_bridge.patch_port_ofport}",
            flow_strings)
