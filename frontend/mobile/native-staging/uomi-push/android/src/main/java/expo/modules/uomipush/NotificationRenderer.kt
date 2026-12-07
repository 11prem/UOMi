package expo.modules.uomipush

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat

/**
 * Turns one push into an Android notification. A UnifiedPush message does NOT show anything by itself: the distributor
 * only hands the bytes to the app, so this is what makes the notification appear, with the app closed or the screen locked.
 *
 * The payload is the JSON the server builds (services/push_senders.py `unifiedpush_payload`):
 *   {"id": 42, "title": "...", "body": "...", "type": "...", "url": "uomi://payment/7"}
 */
object NotificationRenderer {
  const val CHANNEL_ID = "uomi_notifications"
  private const val APP_SCHEME = "uomi"

  data class Content(val id: Int, val title: String?, val body: String?, val url: String?)

  fun show(context: Context, content: Content) {
    val manager = NotificationManagerCompat.from(context)
    if (!manager.areNotificationsEnabled()) return // the person turned UOMi's notifications off in the phone settings
    ensureChannel(context)

    // The full text shows on the lock screen (the product decision: PUSH_SHOW_DETAILS=true). Whether a push carries names and
    // amounts at all is the server's choice (PUSH_SHOW_DETAILS=false sends only "You have a new notification"); a person can
    // still hide sensitive content for every app in the phone's own lock-screen settings.
    val notification = NotificationCompat.Builder(context, CHANNEL_ID)
      .setSmallIcon(R.drawable.ic_stat_uomi)
      .setContentTitle(content.title ?: "UOMi")
      .setContentText(content.body)
      .setStyle(NotificationCompat.BigTextStyle().bigText(content.body))
      .setPriority(NotificationCompat.PRIORITY_HIGH) // heads-up and sound on Android 7 and older; newer versions use the channel
      .setDefaults(NotificationCompat.DEFAULT_ALL)
      .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
      .setAutoCancel(true)
      .setContentIntent(openIntent(context, content))
      .build()

    try {
      manager.notify(content.id, notification)
    } catch (_: SecurityException) {
      // POST_NOTIFICATIONS was revoked between the check above and now: nothing to show
    }
  }

  /** A tap opens the screen the link names (expo-router handles it), or just the app when there is no usable link. */
  private fun openIntent(context: Context, content: Content): PendingIntent {
    val intent = linkIntent(context, content.url)
      ?: context.packageManager.getLaunchIntentForPackage(context.packageName)
      ?: Intent()
    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP) // not CLEAR_TASK: an open app stays as it is
    return PendingIntent.getActivity(context, content.id, intent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
  }

  /** Only a uomi:// link, and only to this app: a push is data from the network and must never open anything else. */
  private fun linkIntent(context: Context, url: String?): Intent? {
    if (url == null || !url.startsWith("$APP_SCHEME://")) return null
    return Intent(Intent.ACTION_VIEW, Uri.parse(url)).setPackage(context.packageName)
  }

  private fun ensureChannel(context: Context) {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
    val channel = NotificationChannel(CHANNEL_ID, "UOMi notifications", NotificationManager.IMPORTANCE_HIGH).apply {
      description = "Expenses, payments and reminders from your spaces"
      lockscreenVisibility = Notification.VISIBILITY_PUBLIC
    }
    NotificationManagerCompat.from(context).createNotificationChannel(channel) // creating it again changes nothing
  }
}
