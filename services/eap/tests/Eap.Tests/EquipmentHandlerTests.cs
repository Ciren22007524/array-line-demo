using Eap.Contracts;
using Eap.Host;
using Equipment.Simulator;
using Secs4Net;
using static Secs4Net.Item;

namespace Eap.Tests;

/// <summary>機台端訊息處理（不經 socket）。</summary>
public class EquipmentHandlerTests
{
    private static EquipmentHandler Communicating() => new(new EquipmentState { Communicating = true });

    [Fact]
    public void Messages_before_S1F13_are_aborted_with_SxF0()
    {
        var handler = new EquipmentHandler(new EquipmentState());
        var result = handler.Handle(new SecsMessage(1, 3, true) { SecsItem = L() }, 7, 0);
        Assert.Equal((byte)1, result.Reply!.S);
        Assert.Equal((byte)0, result.Reply.F);
        Assert.Null(result.S9);

        var established = handler.Handle(new SecsMessage(1, 13, true) { SecsItem = L() }, 8, 0);
        Assert.Equal((byte)14, established.Reply!.F);
        Assert.Equal(CommAck.Accepted, established.Reply.SecsItem![0].FirstValue<byte>());
        Assert.Equal(EquipmentInfo.ModelName, established.Reply.SecsItem[1][0].GetString());
        Assert.True(handler.State.Communicating);
    }

    [Fact]
    public void S6F23_reports_no_data_busy_and_accepts_transmit_or_purge()
    {
        var handler = Communicating();
        byte Rsda(HandlerResult result) => result.Reply!.SecsItem!.FirstValue<byte>();
        HandlerResult Request(byte rsdc) => handler.Handle(new SecsMessage(6, 23, true) { SecsItem = U1(rsdc) }, 1, 0);

        var empty = Request(Rsdc.Transmit);
        Assert.Equal((byte)24, empty.Reply!.F);
        Assert.Equal(Eap.Contracts.Rsda.NoSpoolData, Rsda(empty));
        Assert.Null(empty.Spool);

        handler.State.SpoolActual = 3;
        var purge = Request(Rsdc.Purge);
        Assert.Equal((Eap.Contracts.Rsda.Ok, SpoolAction.Purge), (Rsda(purge), purge.Spool!.Value));
        Assert.False(handler.State.SpoolTransmitting);

        var transmit = Request(Rsdc.Transmit);
        Assert.Equal((Eap.Contracts.Rsda.Ok, SpoolAction.Transmit), (Rsda(transmit), transmit.Spool!.Value));
        Assert.True(handler.State.SpoolTransmitting);
        var busy = Request(Rsdc.Transmit);
        Assert.Equal(Eap.Contracts.Rsda.Busy, Rsda(busy));
        Assert.Null(busy.Spool);

        foreach (var bad in new Item[] { U1(2), A("0"), L() })
        {
            var rejected = handler.Handle(new SecsMessage(6, 23, true) { SecsItem = bad }, 9, 0);
            Assert.Null(rejected.Reply);
            Assert.Equal((byte)7, rejected.S9!.F);
        }
    }

    [Fact]
    public void S7F3_overwrites_existing_recipes_unless_running_or_invalid()
    {
        var handler = Communicating();
        byte Ackc7(Item body) => handler.Handle(new SecsMessage(7, 3, true) { SecsItem = body }, 1, 0).Reply!.SecsItem!.FirstValue<byte>();
        Assert.Equal((byte)0, Ackc7(L(A("PH-DEMO-A"), A("{\"v\":2}"))));
        Assert.Equal("{\"v\":2}", handler.State.Recipes["PH-DEMO-A"]);
        Assert.Equal(AckC7.PpidNotFound, Ackc7(L(A("PH-NEW"), A("{}"))));
        Assert.Equal(AckC7.LengthError, Ackc7(L(A("PH-DEMO-A"), A(""))));
        Assert.Equal(AckC7.LengthError, Ackc7(L(A("PH-DEMO-A"), A(new string('x', 4097)))));
        handler.State.CurrentPpid = "PH-DEMO-A";
        handler.State.ProcessState = ProcessState.Executing;
        Assert.Equal(AckC7.PermissionNotGranted, Ackc7(L(A("PH-DEMO-A"), A("{}"))));
        Assert.Equal((byte)0, Ackc7(L(A("PH-DEMO-B"), A("{}"))));
        Assert.Equal("{\"v\":2}", handler.State.Recipes["PH-DEMO-A"]);
        Assert.Equal((byte)7, handler.Handle(new SecsMessage(7, 3, true) { SecsItem = A("PH-DEMO-A") }, 2, 0).S9!.F);
    }

    [Fact]
    public void Recipe_store_keeps_versions_deduplicates_uploads_and_persists()
    {
        var path = Path.Combine(Path.GetTempPath(), $"recipes-{Guid.NewGuid():N}.json");
        try
        {
            var store = new RecipeStore(path, () => DateTimeOffset.Parse("2026-12-22T00:00:00Z"));
            Assert.Equal(1, store.Golden("PH-DEMO-A").Version);
            var (draft, created) = store.AddDraft("PH-DEMO-A", "{\"v\":2}", "usr_a");
            Assert.True(created);
            Assert.Equal((draft, false), store.AddDraft("PH-DEMO-A", "{\"v\":2}", "usr_b"));
            Assert.Equal((1, false), (store.AddDraft("PH-DEMO-A", RecipeStore.Baseline["PH-DEMO-A"], "usr_b").Version.Version, false));
            Assert.Equal(400, Assert.Throws<RecipeException>(() => store.AddDraft("PH-DEMO-A", "", "u")).Status);
            Assert.Equal(404, Assert.Throws<RecipeException>(() => store.Approve("PH-DEMO-A", 9, "u")).Status);
            store.Approve("PH-DEMO-A", 2, "usr_c");

            var reloaded = new RecipeStore(path);
            Assert.Equal((2, "usr_c"), (reloaded.Golden("PH-DEMO-A").Version, reloaded.Golden("PH-DEMO-A").ApprovedBy));
            Assert.Equal(RecipeStatus.Superseded, reloaded.History("PH-DEMO-A")[0].Status);
            Assert.False(File.Exists(path + ".tmp"));
        }
        finally
        {
            File.Delete(path);
        }
    }

    [Fact]
    public void Spool_counts_are_readable_as_U4_status_variables()
    {
        var handler = Communicating();
        handler.State.SpoolActual = 4;
        handler.State.SpoolTotal = 9;
        var items = handler.Handle(new SecsMessage(1, 3, true) { SecsItem = L(U4(Svid.SpoolCountActual), U4(Svid.SpoolCountTotal)) }, 1, 0)
            .Reply!.SecsItem!.Items;
        Assert.Equal((SecsFormat.U4, 4u, 9u), (items[0].Format, items[0].FirstValue<uint>(), items[1].FirstValue<uint>()));
        // 空清單仍只回 Svid.All 的五個值，舊版 EAP 的 ParseStatus 不受影響。
        EquipmentLink.ParseStatus(handler.Handle(new SecsMessage(1, 3, true) { SecsItem = L() }, 2, 0).Reply!);
    }

    [Fact]
    public void S1F17_goes_online_and_reports_already_online_the_second_time()
    {
        var handler = Communicating();
        Assert.Equal(ControlState.EquipmentOffline, handler.State.ControlState);
        Assert.Equal(OnlineAck.Accepted, handler.Handle(new SecsMessage(1, 17, true), 1, 0).Reply!.SecsItem!.FirstValue<byte>());
        Assert.Equal(ControlState.OnlineRemote, handler.State.ControlState);
        Assert.Equal(OnlineAck.AlreadyOnline, handler.Handle(new SecsMessage(1, 17, true), 2, 0).Reply!.SecsItem!.FirstValue<byte>());
    }

    [Fact]
    public void S1F3_with_empty_list_returns_all_svids_that_the_host_can_parse()
    {
        var handler = Communicating();
        handler.State.ControlState = ControlState.OnlineRemote;
        handler.State.CurrentPpid = "PH-DEMO-A";
        handler.State.LotId = "SIM-LOT";
        var reply = handler.Handle(new SecsMessage(1, 3, true) { SecsItem = L() }, 3, 0).Reply!;
        Assert.Equal((byte)4, reply.F);
        var status = EquipmentLink.ParseStatus(reply);
        Assert.Equal(new EquipmentStatus(ControlState.OnlineRemote, ProcessState.Idle, "PH-DEMO-A", 23.5f, "SIM-LOT"), status);
    }

    [Fact]
    public void S1F3_returns_requested_svids_in_order_and_zero_length_for_unknown()
    {
        var reply = Communicating().Handle(new SecsMessage(1, 3, true) { SecsItem = L(U4(Svid.StageTemperature), U4(9999), U4(Svid.ControlState)) }, 4, 0).Reply!;
        var items = reply.SecsItem!.Items;
        Assert.Equal(3, items.Length);
        Assert.Equal(SecsFormat.F4, items[0].Format);
        Assert.Equal(SecsFormat.List, items[1].Format);
        Assert.Equal(0, items[1].Count);
        Assert.Equal((byte)ControlState.EquipmentOffline, items[2].FirstValue<byte>());
    }

    [Theory]
    [InlineData(1, 99, 5)]
    [InlineData(2, 99, 5)]
    [InlineData(64, 1, 3)]
    public void Unsupported_messages_send_S9_with_original_header(byte stream, byte function, byte expected)
    {
        var result = Communicating().Handle(new SecsMessage(stream, function, true), 0x01020304, 0x0007);
        Assert.Null(result.Reply);
        Assert.Equal((byte)9, result.S9!.S);
        Assert.Equal(expected, result.S9.F);
        Assert.False(result.S9.ReplyExpected);
        var header = result.S9.SecsItem!.GetMemory<byte>().ToArray();
        Assert.Equal(new byte[] { 0x00, 0x07, (byte)(stream | 0x80), function, 0, 0, 1, 2, 3, 4 }, header);
    }

    [Fact]
    public void ParseStatus_rejects_wrong_shape_or_format()
    {
        Assert.Throws<HandshakeException>(() => EquipmentLink.ParseStatus(new SecsMessage(1, 4, false) { SecsItem = L(U1(5)) }));
        Assert.Throws<HandshakeException>(() => EquipmentLink.ParseStatus(new SecsMessage(1, 4, false)
        {
            SecsItem = L(U4(5), U1(0), A(""), F4(1), A("")),
        }));
        Assert.Throws<HandshakeException>(() => EquipmentLink.ParseStatus(new SecsMessage(1, 4, false)
        {
            SecsItem = L(U1(9), U1(0), A(""), F4(1), A("")),
        }));
    }
}
