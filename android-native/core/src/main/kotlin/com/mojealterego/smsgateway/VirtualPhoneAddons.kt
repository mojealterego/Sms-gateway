package com.mojealterego.smsgateway

/** Additional native domain contracts from the Virtual Phone PDF. */
data class MessageItem(
    val id: String,
    val senderAlias: String,
    val recipientNumber: String,
    val body: String,
    val timestamp: Long,
    val isIncoming: Boolean,
    val isMms: Boolean = false,
    val mediaUrl: String? = null,
)

data class RtpQuality(
    val packets: Long,
    val lost: Long,
    val jitterMs: Double,
    val roundTripMs: Double,
) {
    init {
        require(packets >= 0 && lost in 0..packets) { "invalid RTP packet counters" }
        require(jitterMs in 0.0..60_000.0 && roundTripMs in 0.0..60_000.0) { "RTP timing out of range" }
    }

    val lossRatio: Double get() = if (packets == 0L) 0.0 else lost.toDouble() / packets.toDouble()
}

data class EnumRoute(val e164: String, val sipUri: String)

class VirtualPhoneAddons {
    fun enumRoute(e164: String, domain: String = "gowm-x.internal"): EnumRoute {
        require(Regex("^\\+[1-9]\\d{7,14}$").matches(e164)) { "invalid E.164" }
        require(Regex("^[A-Za-z0-9.-]{1,253}$").matches(domain)) { "invalid ENUM domain" }
        return EnumRoute(e164, "sip:$e164@$domain")
    }

    fun createMessage(
        senderAlias: String,
        recipientNumber: String,
        body: String,
        isMms: Boolean = false,
        mediaUrl: String? = null,
    ): MessageItem {
        require(senderAlias.length in 1..64) { "invalid sender alias" }
        require(recipientNumber.length in 8..16) { "invalid recipient number" }
        require(body.length <= 1600) { "message exceeds gateway limit" }
        require(mediaUrl == null || mediaUrl.startsWith("https://")) { "media URL must use HTTPS" }
        return MessageItem("msg-${body.hashCode()}-${recipientNumber.hashCode()}", senderAlias, recipientNumber, body, System.currentTimeMillis(), false, isMms, mediaUrl)
    }
}
